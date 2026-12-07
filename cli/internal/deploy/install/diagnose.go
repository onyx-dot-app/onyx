package install

import (
	"context"
	"encoding/json"
	"fmt"
	"strings"
)

type containerFacts struct {
	Name      string  `json:"name"`
	Restarts  int     `json:"restarts"`
	ExitCode  int     `json:"exit"`
	OOMKilled bool    `json:"oom"`
	Error     string  `json:"error"`
	Health    *health `json:"health"`
}

type health struct {
	Status        string
	FailingStreak int
	Log           []healthProbe
}

type healthProbe struct {
	ExitCode int
	Output   string
}

const inspectFormat = `{"name":{{json .Name}},"restarts":{{.RestartCount}},` +
	`"exit":{{.State.ExitCode}},"oom":{{.State.OOMKilled}},"error":{{json .State.Error}},` +
	`"health":{{if .State.Health}}{{json .State.Health}}{{else}}null{{end}}}`

func (in *installer) inspectFacts(ctx context.Context, names []string) map[string]containerFacts {
	if len(names) == 0 {
		return nil
	}
	args := append([]string{"inspect", "--format", inspectFormat}, names...)
	res, err := in.deps.Runner.Run(ctx, in.docker.Command(nil, args...))
	if err != nil {
		return nil
	}
	facts := make(map[string]containerFacts, len(names))
	for _, line := range strings.Split(strings.TrimSpace(res.Stdout), "\n") {
		var f containerFacts
		if json.Unmarshal([]byte(line), &f) != nil {
			continue
		}
		f.Name = strings.TrimPrefix(f.Name, "/")
		facts[f.Name] = f
	}
	return facts
}

const crashLoop = 3

func (f containerFacts) diagnose(status string) string {
	switch {
	case f.OOMKilled:
		return "ran out of memory and was killed — give Docker more memory, or reinstall with --lite"
	case f.Error != "":
		return "could not start: " + firstLine(f.Error)
	case f.Restarts >= crashLoop:
		return fmt.Sprintf("has restarted %d times (%s) — it is crash-looping, not starting",
			f.Restarts, exitReason(f.ExitCode))
	case healthDetail(status) == "waiting":
		return ""
	case f.probe() != "":
		return "is running, but its health check keeps failing: " + f.probe()
	case strings.Contains(status, "(unhealthy)"):
		return "is running, but its health check is failing"
	case strings.HasPrefix(status, "Created"):
		return "was created but never started"
	case strings.HasPrefix(status, "Exited"), strings.HasPrefix(status, "Restarting"):
		return fmt.Sprintf("is not running (%s)", exitReason(f.ExitCode))
	}
	return ""
}

func (f containerFacts) probe() string {
	if f.Health == nil {
		return ""
	}
	for i := len(f.Health.Log) - 1; i >= 0; i-- {
		if entry := f.Health.Log[i]; entry.ExitCode != 0 {
			return firstLine(entry.Output)
		}
	}
	return ""
}

func exitReason(code int) string {
	switch code {
	case 0:
		return "exit 0 — a clean shutdown"
	case 137:
		return "exit 137 — killed, usually by a memory limit"
	case 143:
		return "exit 143 — stopped by a signal"
	}
	return fmt.Sprintf("exit %d", code)
}

func firstLine(s string) string {
	s = strings.TrimSpace(s)
	if i := strings.IndexByte(s, '\n'); i != -1 {
		s = strings.TrimSpace(s[:i])
	}
	const maxLen = 120
	if len(s) > maxLen {
		s = strings.TrimSpace(s[:maxLen]) + "…"
	}
	return s
}
