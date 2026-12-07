package install

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"slices"
	"strings"
	"sync/atomic"
	"time"

	"github.com/onyx-dot-app/onyx/cli/internal/deploy/ui"
	"github.com/onyx-dot-app/onyx/cli/internal/version"
)

const (
	progressJSON  = "json"
	progressPlain = "plain"

	minProgressVersion     = "2.19.0"
	minProgressJSONVersion = "2.29.0"

	minPullPolicyVersion = "2.22.0"
)

const (
	progressRefresh    = 150 * time.Millisecond
	healthPollInterval = 2 * time.Second
	// maxProgressRows caps a checklist. The deployment has a handful of
	// images and containers, so more rows than this means the output wasn't
	// what we parsed it as, and the wizard pane must not grow past the screen.
	maxProgressRows = 24
)

func (in *installer) progressMode(ctx context.Context) string {
	if in.wiz == nil || in.opts.Verbose || in.compose == nil {
		return ""
	}
	switch {
	case in.composeAtLeast(ctx, minProgressJSONVersion):
		return progressJSON
	case in.composeAtLeast(ctx, minProgressVersion):
		return progressPlain
	case !in.composeVersionKnown(ctx):
		return progressPlain
	default:
		return ""
	}
}

func (in *installer) composeAtLeast(ctx context.Context, min string) bool {
	if !in.composeVersionKnown(ctx) {
		return false
	}
	have, _ := version.Parse(in.compose.Version(ctx))
	want, _ := version.Parse(min)
	return !have.LessThan(want)
}

func (in *installer) composeVersionKnown(ctx context.Context) bool {
	if in.compose == nil {
		return false
	}
	_, ok := version.Parse(in.compose.Version(ctx))
	return ok
}

type composeEvent struct {
	ID       string `json:"id"`
	ParentID string `json:"parent_id"`
	Text     string `json:"text"`
	Status   string `json:"status"`
	Current  int64  `json:"current"`
	Total    int64  `json:"total"`
	Percent  int    `json:"percent"`
}

type checklist struct {
	services func([]ui.ServiceRow)
	extra    func(string)

	order []string
	last  time.Time
}

func (c *checklist) track(name string) (known, created bool) {
	for _, n := range c.order {
		if n == name {
			return true, false
		}
	}
	if len(c.order) >= maxProgressRows {
		return false, false
	}
	c.order = append(c.order, name)
	return true, true
}

func (c *checklist) due(structural bool) bool {
	if !structural && time.Since(c.last) < progressRefresh {
		return false
	}
	c.last = time.Now()
	return true
}

type pullProgress struct {
	checklist
	images map[string]*pullImage
}

type pullImage struct {
	done   bool
	phase  string
	rank   int
	note   string
	layers map[string]*pullLayer
}

type pullLayer struct{ current, total int64 }

func newPullProgress(services func([]ui.ServiceRow), extra func(string)) *pullProgress {
	return &pullProgress{
		checklist: checklist{services: services, extra: extra},
		images:    map[string]*pullImage{},
	}
}

// line consumes one output line. It is called from the single goroutine
// draining the command's output, so the state needs no lock.
func (p *pullProgress) line(s string) {
	if e, ok := decodeEvent(s); ok {
		if known, structural := p.event(e); known && p.due(structural) {
			p.publish()
		}
	}
}

func (p *pullProgress) event(e composeEvent) (known, structural bool) {
	if e.ParentID == "" {
		return p.imageEvent(e.ID, e.Text)
	}
	phase, ok := pullPhases[e.Text]
	if !ok {
		return false, false
	}
	img, _ := p.image(e.ParentID)
	if img == nil {
		return false, false
	}
	layer := img.layers[e.ID]
	if layer == nil {
		layer = &pullLayer{}
		img.layers[e.ID] = layer
	}
	switch e.Text {
	case "Downloading":
		layer.current, layer.total = e.Current, e.Total
	case "Download complete", "Pull complete", "Already exists":
		layer.current = layer.total
	}
	if phase.rank > img.rank {
		img.rank, img.phase = phase.rank, phase.word
	}
	return true, false
}

var pullPhases = map[string]struct {
	rank int
	word string
}{
	"Preparing":          {1, "preparing"},
	"Pulling fs layer":   {1, "preparing"},
	"Waiting":            {1, "preparing"},
	"Already exists":     {2, "already present"},
	"Downloading":        {3, "downloading"},
	"Verifying Checksum": {4, "verifying"},
	"Download complete":  {4, "downloaded"},
	"Extracting":         {5, "extracting"},
	"Pull complete":      {6, "unpacked"},
}

func (p *pullProgress) imageEvent(name, text string) (known, structural bool) {
	word := firstWord(text)
	switch word {
	case "Pulling", "Pulled", "Skipped", "Warning", "Error":
	default:
		return false, false
	}
	img, created := p.image(name)
	if img == nil {
		return false, false
	}
	switch word {
	case "Skipped":
		if !strings.Contains(text, "already present") {
			img.note = "skipped"
		}
	case "Error":
		img.note = "failed"
	case "Warning":
		img.note = "warning"
	}
	done := word != "Pulling"
	structural = created || img.done != done
	img.done = done
	return true, structural
}

func (p *pullProgress) image(name string) (img *pullImage, created bool) {
	known, created := p.track(name)
	if !known {
		return nil, false
	}
	img = p.images[name]
	if img == nil {
		img = &pullImage{layers: map[string]*pullLayer{}}
		p.images[name] = img
	}
	return img, created
}

func (p *pullProgress) publish() {
	rows := make([]ui.ServiceRow, 0, len(p.order))
	done := 0
	var current, total int64
	for _, name := range p.order {
		img := p.images[name]
		cur, tot := img.bytes()
		current, total = current+cur, total+tot
		row := ui.ServiceRow{Name: name, Ready: img.done}
		switch {
		case img.done:
			done++
			row.Detail = img.finished()
		case cur < tot:
			row.Detail = fmt.Sprintf("%d%%  %s / %s", cur*100/tot, humanBytes(cur), humanBytes(tot))
		default:
			row.Detail = img.phase
		}
		rows = append(rows, row)
	}
	p.services(rows)

	extra := fmt.Sprintf("%d/%d images", done, len(rows))
	if total > 0 {
		extra += fmt.Sprintf(" · %s / %s", humanBytes(current), humanBytes(total))
	}
	p.extra(extra)
}

func (img *pullImage) finished() string {
	if img.note != "" {
		return img.note
	}
	return "pulled"
}

func (img *pullImage) bytes() (current, total int64) {
	for _, l := range img.layers {
		current, total = current+l.current, total+l.total
	}
	return current, total
}

type startProgress struct {
	checklist
	project    string
	states     map[string]string
	reported   atomic.Bool
	waitHealth bool
}

func newStartProgress(services func([]ui.ServiceRow), extra func(string), waitHealth bool, project string) *startProgress {
	return &startProgress{
		checklist:  checklist{services: services, extra: extra},
		waitHealth: waitHealth,
		project:    project,
		states:     map[string]string{},
	}
}

func (p *startProgress) line(s string) {
	e, ok := decodeEvent(s)
	if !ok {
		return
	}
	name, isContainer := strings.CutPrefix(e.ID, "Container ")
	if !isContainer {
		return
	}
	word := strings.TrimSuffix(firstWord(e.Status), ":")
	if _, ok := startPhases[word]; !ok {
		return
	}
	name = shortContainerName(name, p.project)
	known, created := p.track(name)
	if !known {
		return
	}
	structural := created || p.ready(p.states[name]) != p.ready(word)
	p.states[name] = word
	if p.due(structural) {
		p.publish()
	}
}

func (p *startProgress) publish() {
	rows := make([]ui.ServiceRow, 0, len(p.order))
	done := 0
	for _, name := range p.order {
		ready := p.ready(p.states[name])
		if ready {
			done++
		}
		rows = append(rows, ui.ServiceRow{Name: name, Detail: startPhases[p.states[name]], Ready: ready})
	}
	p.services(rows)
	p.extra(fmt.Sprintf("%d/%d ready", done, len(rows)))
	p.reported.Store(true)
}

func (p *startProgress) reporting() bool { return p.reported.Load() }

func (p *startProgress) ready(word string) bool {
	switch word {
	case "Healthy", "Exited", "Skipped":
		return true
	case "Started", "Running", "Restarted":
		return !p.waitHealth
	}
	return false
}

var startPhases = map[string]string{
	"Creating":   "creating",
	"Created":    "created",
	"Recreate":   "replacing",
	"Recreated":  "replaced",
	"Restart":    "restarting",
	"Restarted":  "restarted",
	"Stopping":   "stopping",
	"Stopped":    "stopped",
	"Killing":    "stopping",
	"Killed":     "stopped",
	"Removing":   "removing",
	"Removed":    "removed",
	"Starting":   "starting",
	"Started":    "started",
	"Running":    "running",
	"Waiting":    "waiting",
	"Healthy":    "healthy",
	"Exited":     "exited",
	"Skipped":    "skipped",
	"Error":      "failed",
	"Restarting": "restarting",
}

type healthWatch struct {
	quiet func() bool
	// before maps each service to the container that was serving it when the
	// phase began. `docker ps` cannot see an intent, only containers, so this
	// is what tells a container still awaiting its turn from its replacement.
	before   map[string]string
	recreate bool
	project  string
}

func watchRows(psOutput string, w healthWatch) (rows []ui.ServiceRow, ready int) {
	seen := map[string]bool{}
	for _, line := range strings.Split(strings.TrimSpace(psOutput), "\n") {
		parts := strings.SplitN(line, "\t", 3)
		if len(parts) != 3 {
			continue
		}
		name, id, status := shortContainerName(parts[0], w.project), parts[1], parts[2]
		seen[name] = true
		if w.recreate && w.before[name] == id {
			rows = append(rows, ui.ServiceRow{Name: name, Detail: "pending"})
			continue
		}
		done := healthy(status)
		if done {
			ready++
		}
		rows = append(rows, ui.ServiceRow{Name: name, Detail: healthDetail(status), Ready: done})
	}
	for name := range w.before {
		if !seen[name] {
			rows = append(rows, ui.ServiceRow{Name: name, Detail: "restarting"})
		}
	}
	slices.SortFunc(rows, func(a, b ui.ServiceRow) int { return strings.Compare(a.Name, b.Name) })
	return rows, ready
}

func healthy(status string) bool {
	return strings.Contains(status, "(healthy)") ||
		(strings.HasPrefix(status, "Up") && !strings.Contains(status, "health"))
}

func healthDetail(status string) string {
	switch {
	case strings.Contains(status, "(healthy)"):
		return "healthy"
	case strings.Contains(status, "(unhealthy)"):
		return "unhealthy"
	case strings.Contains(status, "health: starting"), strings.Contains(status, "(starting)"):
		return "waiting"
	case strings.HasPrefix(status, "Up"):
		return "running"
	}
	return strings.ToLower(firstWord(status))
}

func decodeEvent(s string) (composeEvent, bool) {
	s = strings.TrimSpace(s)
	if s == "" {
		return composeEvent{}, false
	}
	if strings.HasPrefix(s, "{") {
		var e composeEvent
		if err := json.Unmarshal([]byte(s), &e); err != nil || e.ID == "" {
			return composeEvent{}, false
		}
		return e, true
	}
	fields := strings.Fields(s)
	if len(fields) < 2 {
		return composeEvent{}, false
	}
	if _, ok := composeObjects[fields[0]]; ok {
		if len(fields) < 3 {
			return composeEvent{}, false
		}
		return composeEvent{ID: fields[0] + " " + fields[1], Status: strings.Join(fields[2:], " ")}, true
	}
	if isLayerID(fields[0]) {
		return composeEvent{}, false
	}
	return composeEvent{ID: fields[0], Text: strings.Join(fields[1:], " ")}, true
}

func failureTail(captured string, limit int) []string {
	var lines []string
	for _, raw := range strings.Split(captured, "\n") {
		line := strings.TrimSpace(raw)
		if strings.HasPrefix(line, "{") {
			line = readableEvent(line)
		}
		if line == "" {
			continue
		}
		lines = append(lines, line)
	}
	if len(lines) > limit {
		lines = lines[len(lines)-limit:]
	}
	return lines
}

func readableEvent(line string) string {
	var e composeEvent
	if err := json.Unmarshal([]byte(line), &e); err != nil {
		return line
	}
	return strings.TrimSpace(e.ID + " " + strings.TrimSpace(e.Text+" "+e.Status))
}

var composeObjects = map[string]struct{}{
	"Container": {}, "Network": {}, "Volume": {}, "Image": {},
}

func shortContainerName(name, project string) string {
	name = strings.TrimPrefix(name, project+"-")
	if i := strings.LastIndexByte(name, '-'); i > 0 && isDigits(name[i+1:]) {
		name = name[:i]
	}
	return name
}

func isDigits(s string) bool {
	if s == "" {
		return false
	}
	for _, r := range s {
		if r < '0' || r > '9' {
			return false
		}
	}
	return true
}

func firstWord(s string) string {
	if i := strings.IndexByte(s, ' '); i >= 0 {
		return s[:i]
	}
	return s
}

func isLayerID(s string) bool {
	if len(s) < 8 {
		return false
	}
	for _, r := range s {
		if !strings.ContainsRune("0123456789abcdef", r) {
			return false
		}
	}
	return true
}

func humanBytes(n int64) string {
	const k = 1000
	switch {
	case n < k*k:
		return fmt.Sprintf("%.0f kB", float64(n)/k)
	case n < k*k*k:
		return fmt.Sprintf("%.1f MB", float64(n)/(k*k))
	default:
		return fmt.Sprintf("%.2f GB", float64(n)/(k*k*k))
	}
}

type lineWriter struct {
	buf  bytes.Buffer
	emit func(string)
}

func (w *lineWriter) Write(p []byte) (int, error) {
	w.buf.Write(p)
	for {
		line, err := w.buf.ReadString('\n')
		if err != nil {
			w.buf.WriteString(line)
			return len(p), nil
		}
		w.emit(strings.TrimRight(line, "\r\n"))
	}
}
