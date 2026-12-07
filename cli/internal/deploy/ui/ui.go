// Package ui renders the interactive installer as a single live wizard: a
// full-screen (alt-screen) Bubble Tea program with a step rail, an active
// pane for questions and progress, and a final summary card. The alt screen
// is discarded when the program exits, so the wizard re-prints whatever the
// user still needs (the summary card, or the notes after an abort) to the
// normal screen where it survives in scrollback. The deploy orchestration
// falls back to plain line output when a real TTY isn't driving the run, so
// CI logs and --no-prompt behavior stay stable.
package ui

import (
	"errors"
	"fmt"
	"io"
	"os"
	"strings"
	"sync"
	"time"

	tea "charm.land/bubbletea/v2"
	"charm.land/lipgloss/v2"
	"github.com/charmbracelet/x/ansi"
	"golang.org/x/term"

	"github.com/onyx-dot-app/onyx/cli/internal/iostreams"
)

var (
	accentDark  = lipgloss.Color("6")
	accentLight = lipgloss.Color("25")
	dimDark     = lipgloss.Color("8")
	dimLight    = lipgloss.Color("243")
)

var (
	accent   = lipgloss.NewStyle().Foreground(accentDark).Bold(true)
	dim      = lipgloss.NewStyle().Foreground(dimDark)
	okStyle  = lipgloss.NewStyle().Foreground(lipgloss.Color("2"))
	warnSt   = lipgloss.NewStyle().Foreground(lipgloss.Color("3"))
	errSt    = lipgloss.NewStyle().Foreground(lipgloss.Color("1"))
	railOn   = lipgloss.NewStyle().Bold(true)
	cardBox  = lipgloss.NewStyle().Border(lipgloss.RoundedBorder()).BorderForeground(accentDark).Padding(0, 2)
	paneBox  = lipgloss.NewStyle().Border(lipgloss.RoundedBorder()).BorderForeground(dimDark).Padding(0, 1)
	spinners = []string{"⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"}
)

// BackgroundEnv forces which background the colors are picked for ("light"
// or "dark"), for terminals that don't answer the query or answer it wrongly.
const BackgroundEnv = "ONYX_TERM_BACKGROUND"

var detectOnce sync.Once

// DetectBackground picks the palette for this terminal, once per process.
// Call it before any styled output and before the wizard starts: asking the
// terminal means writing a query and reading the reply in raw mode, which
// only works while nothing else owns the input.
func DetectBackground(ios *iostreams.IOStreams) {
	detectOnce.Do(func() { useBackground(darkBackground(ios)) })
}

func useBackground(dark bool) {
	ac, dc := accentLight, dimLight
	if dark {
		ac, dc = accentDark, dimDark
	}
	accent = accent.Foreground(ac)
	cardBox = cardBox.BorderForeground(ac)
	dim = dim.Foreground(dc)
	paneBox = paneBox.BorderForeground(dc)
}

func darkBackground(ios *iostreams.IOStreams) bool {
	switch strings.ToLower(strings.TrimSpace(os.Getenv(BackgroundEnv))) {
	case "light":
		return false
	case "dark":
		return true
	}
	if !Color(ios) || !ios.IsStdinTTY ||
		!term.IsTerminal(int(os.Stdin.Fd())) || !term.IsTerminal(int(os.Stdout.Fd())) {
		return true
	}
	return lipgloss.HasDarkBackground(os.Stdin, os.Stdout)
}

const promptMark = "◉ "

// Color reports whether styled output belongs on this stream: stdout is a
// terminal and the environment hasn't opted out of color. Piped or redirected
// output stays plain, so `deploy status | grep` sees what it printed.
func Color(ios *iostreams.IOStreams) bool {
	return ios.IsStdoutTTY && os.Getenv("TERM") != "dumb" && os.Getenv("NO_COLOR") == ""
}

// Enabled reports whether the wizard should drive this run.
func Enabled(ios *iostreams.IOStreams) bool {
	return ios.IsStdinTTY && Color(ios)
}

// Painter styles line-oriented output — the plain renderer the non-wizard
// verbs (status, stop, uninstall) print through. Its zero value paints
// nothing, so callers can hold one unconditionally and let it decide.
type Painter struct{ on bool }

// NewPainter returns a Painter that colors only when ios can take it.
func NewPainter(ios *iostreams.IOStreams) Painter { return Painter{on: Color(ios)} }

func (p Painter) Ok(s string) string   { return p.render(okStyle, s) }
func (p Painter) Warn(s string) string { return p.render(warnSt, s) }
func (p Painter) Err(s string) string  { return p.render(errSt, s) }
func (p Painter) Dim(s string) string  { return p.render(dim, s) }

// Accent marks the thing to act on — a URL, or a command meant to be typed
// next. It is the same color the wizard's summary card uses, and it earns its
// place by being rare: a line that highlights everything highlights nothing.
func (p Painter) Accent(s string) string { return p.render(accent, s) }

func (p Painter) render(st lipgloss.Style, s string) string {
	if !p.on || s == "" {
		return s
	}
	return st.Render(s)
}

// ErrAborted is returned when the user cancels (ctrl+c / esc / q).
var ErrAborted = errors.New("cancelled")

// Option is one selectable choice.
type Option struct {
	Label string
	Hint  string
}

// ServiceRow is one item's live state in a phase checklist (an image being
// pulled, a container being started). Detail is the short right-aligned note
// after the name — a download total, or what is happening to the container.
type ServiceRow struct {
	Name   string
	Detail string
	Ready  bool
}

const (
	railWidth     = 22
	minTwoColumn  = 64
	minPaneInner  = 20
	paneChrome    = 4
	cardChrome    = 6
	cursorWidth   = 2
	hintGap       = 2
	defaultWidth  = 80
	defaultHeight = 24
)

// Stages of the rail.
const (
	StageConfigure = iota
	StagePull
	StageStart
	StageDone
	// StageComplete is past the last stage: the rail shows every entry as
	// finished. It is what the run is in while anything is still on screen
	// after the work itself is over.
	StageComplete
)

var stageNames = []string{"Configure", "Pull", "Start", "Done"}

type (
	askSelectMsg struct {
		title string
		opts  []Option
		def   int
		reply chan int
	}
	askInputMsg struct {
		title, def string
		reply      chan *string
	}
	stageMsg     int
	answerMsg    struct{ label, value string }
	noteMsg      struct{ level, text string }
	taskStartMsg string
	taskExtraMsg string
	taskDoneMsg  struct{ ok bool }
	servicesMsg  []ServiceRow
	finishMsg    []string
	abortMsg     struct{}
	tickMsg      struct{}
)

type wizModel struct {
	title         string
	version       string
	stage         int
	answers       []answerMsg
	notes         []noteMsg
	width, height int

	sel    *askSelectMsg
	cursor int
	inp    *askInputMsg
	typed  string

	taskLabel, taskExtra string
	taskBegan            time.Time
	frame                int
	services             []ServiceRow

	card []string

	taskActive bool
	aborted    bool
	userQuit   bool
}

func tick() tea.Cmd {
	return tea.Tick(120*time.Millisecond, func(time.Time) tea.Msg { return tickMsg{} })
}

func (m wizModel) Init() tea.Cmd { return tick() }

func (m wizModel) Update(msg tea.Msg) (tea.Model, tea.Cmd) {
	switch msg := msg.(type) {
	case tickMsg:
		m.frame++
		return m, tick()
	case tea.WindowSizeMsg:
		m.width, m.height = msg.Width, msg.Height
		return m, nil
	case askSelectMsg:
		m.sel, m.cursor = &msg, msg.def
		return m, nil
	case askInputMsg:
		m.inp, m.typed = &msg, msg.def
		return m, nil
	case stageMsg:
		m.stage = int(msg)
		return m, nil
	case answerMsg:
		m.answers = append(m.answers, msg)
		return m, nil
	case noteMsg:
		m.notes = append(m.notes, msg)
		if len(m.notes) > 6 {
			m.notes = m.notes[len(m.notes)-6:]
		}
		return m, nil
	case taskStartMsg:
		m.taskLabel, m.taskExtra, m.taskActive, m.taskBegan = string(msg), "", true, time.Now()
		m.services = nil
		return m, nil
	case taskExtraMsg:
		m.taskExtra = string(msg)
		return m, nil
	case taskDoneMsg:
		m.taskActive = false
		level := "ok"
		if !msg.ok {
			level = "err"
		}
		m.notes = append(m.notes, noteMsg{level, fmt.Sprintf("%s (%ds)", m.taskLabel, int(time.Since(m.taskBegan).Seconds()))})
		return m, nil
	case servicesMsg:
		m.services = msg
		return m, nil
	case finishMsg:
		m.card = msg
		return m, tea.Quit
	case abortMsg:
		m.aborted = true
		return m, tea.Quit
	case tea.KeyPressMsg:
		return m.handleKey(msg)
	}
	return m, nil
}

func (m wizModel) handleKey(key tea.KeyPressMsg) (tea.Model, tea.Cmd) {
	s := key.String()
	if m.sel != nil {
		switch s {
		case "up", "k":
			if m.cursor > 0 {
				m.cursor--
			}
		case "down", "j", "tab":
			if m.cursor < len(m.sel.opts)-1 {
				m.cursor++
			}
		case "1", "2", "3", "4":
			if idx := int(s[0] - '1'); idx < len(m.sel.opts) {
				m.cursor = idx
				m.sel.reply <- m.cursor
				m.sel = nil
			}
		case "enter":
			m.sel.reply <- m.cursor
			m.sel = nil
		case "ctrl+c", "esc", "q":
			m.sel.reply <- -1
			m.sel = nil
			m.aborted, m.userQuit = true, true
			return m, tea.Quit
		}
		return m, nil
	}
	if m.inp != nil {
		switch s {
		case "enter":
			v := strings.TrimSpace(m.typed)
			if v == "" {
				v = m.inp.def
			}
			m.inp.reply <- &v
			m.inp = nil
		case "ctrl+c", "esc":
			m.inp.reply <- nil
			m.inp = nil
			m.aborted, m.userQuit = true, true
			return m, tea.Quit
		case "backspace":
			if r := []rune(m.typed); len(r) > 0 {
				m.typed = string(r[:len(r)-1])
			}
		case "ctrl+u":
			m.typed = ""
		default:
			if len([]rune(s)) == 1 && !strings.Contains(s, "+") {
				m.typed += s
			}
		}
		return m, nil
	}
	if s == "ctrl+c" {
		m.aborted, m.userQuit = true, true
		return m, tea.Quit
	}
	return m, nil
}

func renderNote(n noteMsg, live bool) string {
	switch n.level {
	case "ok":
		return okStyle.Render("✓ ") + n.text
	case "warn":
		return warnSt.Render("⚠ ") + n.text
	case "err":
		return errSt.Render("✗ ") + n.text
	default:
		if live {
			return dim.Render("  " + n.text)
		}
		return "  " + n.text
	}
}

func (m wizModel) View() tea.View {
	width, height := m.width, m.height
	if width <= 0 {
		width = defaultWidth
	}
	if height <= 0 {
		height = defaultHeight
	}
	twoColumn := width >= minTwoColumn

	inner := width - paneChrome
	if twoColumn {
		inner -= railWidth
	}
	inner = max(inner, minPaneInner)

	head := []string{"", " " + truncate(accent.Render("🚀 "+m.title)+" "+dim.Render(m.version), width-1), ""}
	help := " ↑/↓ move · enter confirm · ctrl+c quit"
	if !twoColumn {
		help = " ↑/↓ · enter · ctrl+c"
	}
	foot := []string{"", dim.Render(help)}
	var rail []string
	if !twoColumn {
		rail = m.compactRail(width - 1)
	}
	notes := make([]string, 0, len(m.notes))
	for _, n := range m.notes {
		notes = append(notes, truncate(renderNote(n, true), width-1))
	}

	budget := height - len(head) - len(rail) - len(notes) - len(foot) - 2
	pane := paneBox.Width(inner + paneChrome).Render(strings.Join(m.paneLines(inner, max(budget, 3)), "\n"))

	lines := make([]string, 0, height)
	lines = append(lines, head...)
	if twoColumn {
		lines = append(lines, strings.Split(lipgloss.JoinHorizontal(lipgloss.Top,
			lipgloss.NewStyle().Width(railWidth).Render(strings.Join(m.railLines(railWidth-1), "\n")),
			pane), "\n")...)
	} else {
		lines = append(lines, rail...)
		lines = append(lines, strings.Split(pane, "\n")...)
	}

	for len(notes) > 0 && len(lines)+len(notes)+len(foot) > height {
		notes = notes[1:]
	}
	lines = append(append(lines, notes...), foot...)
	if len(lines) > height {
		lines = lines[:height]
	}

	v := tea.NewView(strings.Join(lines, "\n"))
	v.AltScreen = true
	v.WindowTitle = m.title
	return v
}

func (m wizModel) railLines(width int) []string {
	var rail []string
	for i, name := range stageNames {
		mark, style := "○", dim
		switch {
		case i < m.stage:
			mark, style = okStyle.Render("✓"), okStyle
		case i == m.stage:
			mark, style = accent.Render("●"), railOn
		}
		rail = append(rail, truncate(fmt.Sprintf(" %s %s", mark, style.Render(name)), width))
	}
	rail = append(rail, "")
	for _, a := range m.answers {
		rail = append(rail, truncate(dim.Render(fmt.Sprintf(" %-8s", a.label))+accent.Render(a.value), width))
	}
	return rail
}

func (m wizModel) compactRail(width int) []string {
	step := dim.Render(fmt.Sprintf("Step %d/%d", min(m.stage+1, len(stageNames)), len(stageNames)))
	lines := []string{truncate(" "+step+" "+railOn.Render(stageNames[min(m.stage, len(stageNames)-1)]), width)}
	if len(m.answers) > 0 {
		parts := make([]string, 0, len(m.answers))
		for _, a := range m.answers {
			parts = append(parts, dim.Render(a.label+" ")+accent.Render(a.value))
		}
		lines = append(lines, truncate(" "+strings.Join(parts, dim.Render(" · ")), width))
	}
	return lines
}

func (m wizModel) paneLines(inner, maxLines int) []string {
	switch {
	case m.sel != nil:
		pane := m.selectPane(inner, true, true)
		if len(pane) > maxLines {
			pane = m.selectPane(inner, false, true)
		}
		if len(pane) > maxLines {
			pane = m.selectPane(inner, false, false)
		}
		return clip(pane, maxLines)
	case m.inp != nil:
		return clip(append(wrap(accent.Render(promptMark)+m.inp.title, inner),
			truncate("  "+m.typed+accent.Render("▏"), inner)), maxLines)
	case m.taskActive:
		return clip(m.taskPane(inner, maxLines), maxLines)
	default:
		return []string{dim.Render("…")}
	}
}

func (m wizModel) selectPane(inner int, hints, wrapTitle bool) []string {
	title := accent.Render(promptMark) + m.sel.title
	pane := []string{truncate(title, inner)}
	if wrapTitle {
		pane = wrap(title, inner)
	}
	col := hintColumn(m.sel.opts, inner)
	for i, o := range m.sel.opts {
		cursor, label := "  ", o.Label
		if i == m.cursor {
			cursor, label = accent.Render("› "), accent.Render(o.Label)
		}
		line := cursor + label
		if o.Hint == "" || !hints {
			pane = append(pane, truncate(line, inner))
			continue
		}
		pad := max(col-lipgloss.Width(line), hintGap)
		if lipgloss.Width(line)+pad+lipgloss.Width(o.Hint) <= inner {
			pane = append(pane, line+strings.Repeat(" ", pad)+dim.Render(o.Hint))
			continue
		}
		pane = append(pane, truncate(line, inner))
		for _, h := range wrap(o.Hint, inner-4) {
			pane = append(pane, "    "+dim.Render(h))
		}
	}
	return pane
}

func hintColumn(opts []Option, inner int) int {
	widest := 0
	for _, o := range opts {
		if o.Hint != "" {
			widest = max(widest, lipgloss.Width(o.Label))
		}
	}
	if widest == 0 {
		return 0
	}
	col := cursorWidth + widest + hintGap
	// Lining the hints up must not cost one of them its place beside its
	// option: on a screen where the column would push a hint that fits onto
	// its own line, the ragged layout says the same thing in fewer rows.
	for _, o := range opts {
		if o.Hint == "" {
			continue
		}
		fits := cursorWidth+lipgloss.Width(o.Label)+hintGap+lipgloss.Width(o.Hint) <= inner
		if fits && col+lipgloss.Width(o.Hint) > inner {
			return 0
		}
	}
	return col
}

func clip(lines []string, maxLines int) []string {
	if maxLines < 1 || len(lines) <= maxLines {
		return lines
	}
	return append(lines[:maxLines-1:maxLines-1], dim.Render("  …"))
}

func (m wizModel) taskPane(inner, maxLines int) []string {
	spin := spinners[m.frame%len(spinners)]
	head := fmt.Sprintf("%s %s %s", accent.Render(spin), m.taskLabel,
		dim.Render(fmt.Sprintf("(%ds)", int(time.Since(m.taskBegan).Seconds()))))
	var pane []string
	switch {
	case m.taskExtra == "":
		pane = []string{truncate(head, inner)}
	case lipgloss.Width(head)+1+lipgloss.Width(m.taskExtra) <= inner:
		pane = []string{head + " " + dim.Render(m.taskExtra)}
	default:
		pane = []string{truncate(head, inner), truncate("  "+dim.Render(m.taskExtra), inner)}
	}

	rows := m.services
	if room := maxLines - len(pane); len(rows) > room {
		rows = rows[:max(room-1, 0)]
	}
	for _, svc := range rows {
		mark := dim.Render(spin)
		if svc.Ready {
			mark = okStyle.Render("✓")
		}
		line := fmt.Sprintf("  %s %s", mark, svc.Name)
		if detail := fitDetail(svc.Detail, inner-lipgloss.Width(line)-1); detail != "" {
			gap := max(inner-lipgloss.Width(line)-lipgloss.Width(detail), 1)
			line += strings.Repeat(" ", gap) + dim.Render(detail)
		}
		pane = append(pane, truncate(line, inner))
	}
	if hidden := len(m.services) - len(rows); hidden > 0 {
		pane = append(pane, dim.Render(fmt.Sprintf("  … %d more", hidden)))
	}
	return pane
}

func fitDetail(detail string, room int) string {
	if detail == "" || room < 1 {
		return ""
	}
	if lipgloss.Width(detail) <= room {
		return detail
	}
	parts := strings.Split(detail, "  ")
	for len(parts) > 1 {
		parts = parts[:len(parts)-1]
		if s := strings.TrimSpace(strings.Join(parts, "  ")); lipgloss.Width(s) <= room {
			return s
		}
	}
	return ""
}

func truncate(s string, width int) string {
	if width < 1 {
		return ""
	}
	return ansi.TruncateWc(s, width, "…")
}

func wrap(s string, width int) []string {
	if width < 1 {
		return []string{}
	}
	return strings.Split(ansi.WrapWc(s, width, " -/"), "\n")
}

func wrapHanging(s string, width int) []string {
	body := strings.TrimLeft(s, " ")
	indent := s[:len(s)-len(body)]
	if indent == "" || width-len(indent) < 1 {
		return wrap(s, width)
	}
	segs := wrap(body, width-len(indent))
	for i := range segs {
		segs[i] = indent + segs[i]
	}
	return segs
}

// Wizard drives the model from the orchestration goroutine.
type Wizard struct {
	prog  *tea.Program
	done  chan struct{}
	out   io.Writer
	width int
}

// StartWizard launches the full-screen wizard program. onAbort fires only
// when the user quits the wizard (ctrl+c/esc) so the orchestration can
// cancel any in-flight work — without it, killing the UI would leave
// compose running. A programmatic Abort (teardown before plain output) must
// NOT fire it, or real failures get misreported as cancellations.
func StartWizard(out io.Writer, title, version string, onAbort func()) *Wizard {
	w := &Wizard{
		prog: tea.NewProgram(wizModel{title: title, version: version}),
		done: make(chan struct{}),
		out:  out,
	}
	go func() {
		m, _ := w.prog.Run()
		wm, ok := m.(wizModel)
		if ok {
			w.width = wm.width
			w.printTail(wm)
		}
		close(w.done)
		if ok && wm.userQuit && onAbort != nil {
			onAbort()
		}
	}()
	return w
}

func (w *Wizard) printTail(m wizModel) {
	width := m.width
	if width <= 0 {
		width = defaultWidth
	}
	if m.card != nil {
		inner := max(width-cardChrome, minPaneInner)
		var lines []string
		for _, l := range m.card {
			lines = append(lines, wrapHanging(l, inner)...)
		}
		fmt.Fprintln(w.out, cardBox.Width(inner+cardChrome).Render(strings.Join(lines, "\n")))
		return
	}
	for _, n := range m.notes {
		fmt.Fprintln(w.out, truncate(renderNote(n, false), width))
	}
}

// Select asks an arrow-key question and blocks for the answer.
func (w *Wizard) Select(title string, opts []Option, def int) (int, error) {
	reply := make(chan int, 1)
	w.prog.Send(askSelectMsg{title: title, opts: opts, def: def, reply: reply})
	select {
	case v := <-reply:
		if v < 0 {
			return 0, ErrAborted
		}
		return v, nil
	case <-w.done:
		return 0, ErrAborted
	}
}

// Input asks a free-form value with a prefilled default.
func (w *Wizard) Input(title, def string) (string, error) {
	reply := make(chan *string, 1)
	w.prog.Send(askInputMsg{title: title, def: def, reply: reply})
	select {
	case v := <-reply:
		if v == nil {
			return "", ErrAborted
		}
		return *v, nil
	case <-w.done:
		return "", ErrAborted
	}
}

// Stage advances the rail; Answer records a decision beneath it.
func (w *Wizard) Stage(s int)             { w.prog.Send(stageMsg(s)) }
func (w *Wizard) Answer(label, v string)  { w.prog.Send(answerMsg{label, v}) }
func (w *Wizard) Note(level, text string) { w.prog.Send(noteMsg{level, text}) }

// TaskStart/TaskExtra/TaskDone drive the pane's live task line.
func (w *Wizard) TaskStart(label string)     { w.prog.Send(taskStartMsg(label)) }
func (w *Wizard) TaskExtra(extra string)     { w.prog.Send(taskExtraMsg(extra)) }
func (w *Wizard) TaskDone(ok bool)           { w.prog.Send(taskDoneMsg{ok}) }
func (w *Wizard) Services(rows []ServiceRow) { w.prog.Send(servicesMsg(rows)) }

// Suspend hands the terminal to fn (sudo prompts, provisioning output).
func (w *Wizard) Suspend(fn func() error) error {
	if err := w.prog.ReleaseTerminal(); err != nil {
		return fn()
	}
	defer func() { _ = w.prog.RestoreTerminal() }()
	return fn()
}

// Finish exits the wizard and prints the summary card to the normal screen.
// It blocks until the card has been written, so callers can keep printing
// plain output right after.
func (w *Wizard) Finish(lines ...string) {
	select {
	case <-w.done:
		w.printTail(wizModel{width: w.width, card: lines})
		return
	default:
	}
	w.prog.Send(finishMsg(lines))
	<-w.done
}

// Abort tears the wizard down (no-op after Finish), leaving the accumulated
// notes on the normal screen. It blocks until they have been written.
func (w *Wizard) Abort() {
	select {
	case <-w.done:
		return
	default:
	}
	w.prog.Send(abortMsg{})
	<-w.done
}

// Accent styles a string for emphasis outside the wizard (plain summaries).
func Accent(s string) string { return accent.Render(s) }
