package cmd

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"os"
	"os/signal"
	"strings"
	"syscall"
	"time"

	"github.com/onyx-dot-app/onyx/cli/internal/api"
	"github.com/onyx-dot-app/onyx/cli/internal/approval"
	"github.com/onyx-dot-app/onyx/cli/internal/exitcodes"
	"github.com/onyx-dot-app/onyx/cli/internal/iostreams"
	"github.com/onyx-dot-app/onyx/cli/internal/models"
	"github.com/onyx-dot-app/onyx/cli/internal/overflow"
	"github.com/onyx-dot-app/onyx/cli/internal/parser"
	"github.com/onyx-dot-app/onyx/cli/internal/question"
	"github.com/onyx-dot-app/onyx/cli/internal/sanitize"
	"github.com/spf13/cobra"
)

const defaultMaxOutputBytes = 50000

func newAskCmd(ios *iostreams.IOStreams) *cobra.Command {
	var (
		askAgentID   int
		askAgentName string
		askJSON      bool
		askQuiet     bool
		askPrompt    string
		askApprove   string
		askQuestions string
		maxOutput    int
	)

	cmd := &cobra.Command{
		Use:   "ask [question]",
		Short: "Ask a question and print the answer to stdout",
		Long: `Send a one-shot question to an Onyx agent and print the response.

The question can be provided as a positional argument, via --prompt, or piped
through stdin. When stdin contains piped data, it is sent as context along
with the question from --prompt (or used as the question itself).

When stdout is not a TTY (e.g., called by a script or AI agent), output is
automatically truncated to --max-output bytes and the full response is saved
to a temp file. Set --max-output 0 to disable truncation.

Some tool calls need your approval before they run. On a terminal, ask
prompts for each one; answer d to show all arguments in full. Without a
terminal, or with --json, it never waits: --approve sets the answer. After
the decisions, ask follows the response to its answer. The default, fail,
rejects the tool call, lets the response finish without it, and exits with
code 10. An interrupt at a prompt exits with code 11 and leaves the request
waiting for another client.

The agent can also ask you questions. On a terminal, ask prompts for each
one: answer with an option's number or your own text. Without a terminal, or
with --json, --questions sets the answer. The default, fail, tells the agent
that no one can answer, lets the response finish with the agent's own
judgment, and exits with code 12. skip does the same and exits normally.`,
		Args: cobra.MaximumNArgs(1),
		Example: `  onyx-cli ask "What connectors are available?"
  onyx-cli ask --agent-id 3 "Summarize our Q4 revenue"
  onyx-cli ask --agent-name "Support Agent" "hello"
  onyx-cli ask --json "List all users" | jq '.event.content'
  cat error.log | onyx-cli ask --prompt "Find the root cause"
  echo "what is onyx?" | onyx-cli ask
  onyx-cli ask --approve=reject "File a ticket for this bug"
  onyx-cli ask --questions=skip "Draft the quarterly report"`,
		RunE: func(cmd *cobra.Command, args []string) error {
			cfg, client, err := requireClient()
			if err != nil {
				return err
			}

			if askJSON && askQuiet {
				return exitcodes.New(exitcodes.BadRequest, "--json and --quiet cannot be used together")
			}
			approveDecision, validApprove := map[string]models.ApprovalDecision{
				"fail":    models.RejectApproval,
				"reject":  models.RejectApproval,
				"once":    models.ApproveOnce,
				"session": models.ApproveSession,
			}[askApprove]
			if !validApprove {
				return exitcodes.Newf(exitcodes.BadRequest, "--approve must be fail, reject, once, or session, not %q", askApprove)
			}
			if askQuestions != "fail" && askQuestions != "skip" {
				return exitcodes.Newf(exitcodes.BadRequest, "--questions must be fail or skip, not %q", askQuestions)
			}

			question, err := resolveQuestion(ios, args, askPrompt)
			if err != nil {
				return err
			}

			ctx, stop := signal.NotifyContext(cmd.Context(), os.Interrupt, syscall.SIGTERM)
			defer stop()

			agentID, _, err := resolveAgentSelection(
				ctx,
				client,
				askAgentID,
				cmd.Flags().Changed("agent-id"),
				askAgentName,
				cmd.Flags().Changed("agent-name"),
				cfg.DefaultAgentID,
			)
			if err != nil {
				return err
			}

			// A person answers the prompts on a terminal. Scripts, agents, CI
			// and --json get the --approve and --questions answers instead and
			// never block. A flag that is set answers on a terminal too.
			var prompt *terminalPrompt
			promptApprovals, promptQuestions := !cmd.Flags().Changed("approve"), !cmd.Flags().Changed("questions")
			if !askJSON && (promptApprovals || promptQuestions) && ios.IsStderrTTY && os.Getenv("CI") == "" {
				if ios.IsStdinTTY {
					terminal, _ := ios.In.(*os.File)
					prompt = newTerminalPrompt(ctx, bufio.NewReader(ios.In), terminal)
				} else if tty, err := iostreams.OpenTerminalInput(); err == nil {
					defer func() { _ = tty.Close() }()
					prompt = newTerminalPrompt(ctx, bufio.NewReader(tty), tty)
				}
			}

			streamCtx, cancelStream := context.WithCancel(ctx)
			defer cancelStream()
			parentID := -1
			ch := client.SendMessageStream(
				streamCtx,
				question,
				nil,
				agentID,
				&parentID,
				nil,
				nil,
			)

			isTTY := ios.IsStdoutTTY
			truncateAt := 0 // 0 means no truncation
			if cmd.Flags().Changed("max-output") {
				truncateAt = maxOutput
			} else if !isTTY {
				truncateAt = defaultMaxOutputBytes
			}

			approvalPrompt, questionPrompt := prompt, prompt
			if !promptApprovals {
				approvalPrompt = nil
			}
			if !promptQuestions {
				questionPrompt = nil
			}
			run := &askRun{
				ctx:             ctx,
				streamCtx:       streamCtx,
				cancelStream:    cancelStream,
				ios:             ios,
				client:          client,
				json:            askJSON,
				quiet:           askQuiet,
				isTTY:           isTTY,
				approveDecision: approveDecision,
				failOnApproval:  askApprove == "fail",
				failOnQuestion:  askQuestions == "fail",
				prompt:          approvalPrompt,
				questionPrompt:  questionPrompt,
				ow:              &overflow.Writer{Limit: truncateAt, Quiet: askQuiet, Out: ios.Out, ErrOut: ios.ErrOut},
				ch:              ch,
				asked:           map[string]string{},
				questions:       map[string]models.ToolQuestionRequestEvent{},
				reported:        map[string]bool{},
				ended:           map[string]bool{},
			}
			return run.result(run.follow())
		},
	}

	cmd.Flags().IntVar(&askAgentID, "agent-id", 0, "Agent ID to use")
	cmd.Flags().StringVar(&askAgentName, "agent-name", "", "Agent name to use (exact or unique substring)")
	cmd.Flags().BoolVar(&askJSON, "json", false, "Output NDJSON stream events instead of plain text")
	cmd.Flags().BoolVarP(&askQuiet, "quiet", "q", false, "Buffer output and print once at end (no streaming)")
	cmd.Flags().StringVar(&askPrompt, "prompt", "", "Question text (use with piped stdin context)")
	cmd.Flags().StringVar(&askApprove, "approve", "fail",
		"Answer to tool approval requests when ask cannot prompt: fail (reject and exit 10), reject, once, or session")
	cmd.Flags().StringVar(&askQuestions, "questions", "fail",
		"Answer to the agent's questions when ask cannot prompt: fail (no answer and exit 12) or skip (no answer)")
	cmd.Flags().IntVar(&maxOutput, "max-output", defaultMaxOutputBytes,
		"Max bytes to print before truncating (0 to disable, auto-enabled for non-TTY)")
	return cmd
}

type askRun struct {
	ctx             context.Context
	streamCtx       context.Context
	cancelStream    context.CancelFunc
	ios             *iostreams.IOStreams
	client          *api.Client
	json            bool
	quiet           bool
	isTTY           bool
	approveDecision models.ApprovalDecision
	failOnApproval  bool
	failOnQuestion  bool
	prompt          *terminalPrompt
	questionPrompt  *terminalPrompt
	ow              *overflow.Writer
	ch              <-chan models.StreamEvent
	sessionID       string
	responseID      int
	streamID        int
	// The cursor after the last complete batch of streamID, and the cursor
	// that ch resumed it from.
	cursor, resumedFrom int
	lastErr             error
	gotStop             bool
	awaiting            bool
	continuation        *models.ChatStream
	// A continuation first replays the response from its start. ask drops
	// the replay up to its end marker, so it shows nothing twice.
	replaying   bool
	unavailable bool
	// ch reads the saved response, not a stream, and no decision or answer
	// was sent since; another load of the saved response would show nothing
	// new.
	fromSaved bool
	// The answer text shown so far, as the saved response renders it: a
	// continuation's replay of the saved response replaces the live text up
	// to its end marker.
	answer   strings.Builder
	replayed strings.Builder
	// approvalErr ends the run after a decision or an answer failed. The
	// owner of a running stream stops its response; a waiting response keeps
	// waiting.
	approvalErr error
	// approvalRequired is the exit after --approve=fail rejected a tool
	// call. The response continues without it first.
	approvalRequired error
	// questionUnanswered is the exit after --questions=fail answered that no
	// one can answer. The response continues first.
	questionUnanswered error
	// A prompt was interrupted before its decision or answer.
	undecided bool
	asked     map[string]string
	questions map[string]models.ToolQuestionRequestEvent
	reported  map[string]bool
	// Events that arrived while a prompt waited, handled after it.
	deferred []models.StreamEvent
	ended    map[string]bool
}

func (r *askRun) follow() error {
	for {
		for {
			var event models.StreamEvent
			if len(r.deferred) > 0 {
				event, r.deferred = r.deferred[0], r.deferred[1:]
			} else if next, ok := <-r.ch; ok {
				event = next
			} else {
				break
			}
			if err := r.handle(event); err != nil {
				return err
			}
		}
		more, err := r.continueResponse()
		if err != nil || !more {
			return err
		}
	}
}

func (r *askRun) handle(event models.StreamEvent) error {
	if r.approvalErr != nil || r.undecided {
		// Drain so the stream owner can stop the turn before exit.
		if stop, ok := event.(models.StopEvent); ok {
			r.awaiting = stop.AwaitingUser()
		}
		return nil
	}
	if e, ok := event.(models.StreamCursorEvent); ok {
		r.streamID, r.cursor = e.StreamID, e.NextCursor
		return nil
	}
	if r.replaying {
		switch e := event.(type) {
		case models.ReplayEndEvent:
			r.replaying = false
			r.answer.Reset()
			r.answer.WriteString(r.replayed.String())
			r.replayed.Reset()
			return nil
		case models.MessageDeltaEvent:
			r.replayed.WriteString(e.Content)
			return nil
		case models.ErrorEvent, models.StreamUnavailableEvent:
		case models.ToolApprovalResolvedEvent:
			if _, waited := r.asked[e.ApprovalID]; !waited {
				return nil
			}
		case models.ToolQuestionResolvedEvent:
			if _, waited := r.asked[e.QuestionRequestID]; !waited {
				return nil
			}
		default:
			return nil
		}
	}
	switch e := event.(type) {
	case models.SessionCreatedEvent:
		r.sessionID = e.ChatSessionID
	case models.MessageIDEvent:
		r.streamID = e.ReservedAgentMessageID
		r.responseID = e.ReservedAgentMessageID
	case models.StreamUnavailableEvent:
		r.unavailable = true
		return nil
	case models.MessageDeltaEvent:
		r.answer.WriteString(e.Content)
	case models.StopEvent:
		// Keep draining: the server saves the turn after it sends stop, and
		// the rename after the run reads the saved history.
		r.gotStop = true
		r.awaiting = e.AwaitingUser()
	case models.ToolApprovalRequestEvent:
		if _, seen := r.asked[e.ApprovalID]; seen {
			return nil
		}
	case models.ToolApprovalResolvedEvent:
		if r.reported[e.ApprovalID] {
			return nil
		}
		r.reported[e.ApprovalID] = true
	case models.ToolQuestionRequestEvent:
		if _, seen := r.asked[e.QuestionRequestID]; seen {
			return nil
		}
	case models.ToolQuestionResolvedEvent:
		if r.reported[e.QuestionRequestID] {
			return nil
		}
		r.reported[e.QuestionRequestID] = true
	}
	if r.json {
		return r.emitJSON(event)
	}
	return r.render(event)
}

func (r *askRun) emitJSON(event models.StreamEvent) error {
	wrapped := struct {
		Type  string             `json:"type"`
		Event models.StreamEvent `json:"event"`
	}{
		Type:  event.EventType(),
		Event: event,
	}
	data, err := json.Marshal(wrapped)
	if err != nil {
		return fmt.Errorf("error marshaling event: %w", err)
	}
	fmt.Fprintln(r.ios.Out, string(data))
	switch req := event.(type) {
	case models.ToolApprovalRequestEvent:
		r.answerApproval(req)
	case models.ToolQuestionRequestEvent:
		r.answerQuestions(req)
	}
	if errEvt, ok := event.(models.ErrorEvent); ok {
		if errEvt.StatusCode != 0 {
			r.lastErr = exitcodes.Newf(exitcodes.ForHTTPStatus(errEvt.StatusCode), "%s", sanitize.Terminal(errEvt.Error))
		} else {
			r.lastErr = exitcodes.New(exitcodes.General, sanitize.Terminal(errEvt.Error))
		}
	}
	return nil
}

func (r *askRun) render(event models.StreamEvent) error {
	ios := r.ios
	progress := r.isTTY && !r.quiet
	switch e := event.(type) {
	case models.MessageDeltaEvent:
		r.ow.Write(sanitize.Terminal(e.Content))
	case models.SearchStartEvent:
		if progress {
			if e.IsInternetSearch {
				fmt.Fprintf(ios.ErrOut, "\033[2mSearching the web...\033[0m\n")
			} else {
				fmt.Fprintf(ios.ErrOut, "\033[2mSearching documents...\033[0m\n")
			}
		}
	case models.SearchQueriesEvent:
		if progress {
			for _, q := range e.Queries {
				fmt.Fprintf(ios.ErrOut, "\033[2m  → %s\033[0m\n", sanitize.Terminal(q))
			}
		}
	case models.SearchDocumentsEvent:
		if progress && len(e.Documents) > 0 {
			fmt.Fprintf(ios.ErrOut, "\033[2mFound %d documents\033[0m\n", len(e.Documents))
		}
	case models.ReasoningStartEvent:
		if progress {
			fmt.Fprintf(ios.ErrOut, "\033[2mThinking...\033[0m\n")
		}
	case models.ToolStartEvent:
		if progress && e.ToolName != "" {
			fmt.Fprintf(ios.ErrOut, "\033[2mUsing %s...\033[0m\n", sanitize.Terminal(e.ToolName))
		}
	case models.ToolApprovalRequestEvent:
		r.answerApproval(e)
	case models.ToolApprovalResolvedEvent:
		if title, ok := r.asked[e.ApprovalID]; ok {
			fmt.Fprintf(ios.ErrOut, "%s: %s\n", approval.OutcomeLabel(e.Outcome), title)
		}
	case models.ToolQuestionRequestEvent:
		r.answerQuestions(e)
	case models.ToolQuestionResolvedEvent:
		if req, ok := r.questions[e.QuestionRequestID]; ok {
			fmt.Fprintln(ios.ErrOut, question.Outcome(req, e))
		}
	case models.ErrorEvent:
		if e.StatusCode != 0 {
			return exitcodes.Newf(exitcodes.ForHTTPStatus(e.StatusCode), "%s", sanitize.Terminal(e.Error))
		}
		return exitcodes.New(exitcodes.General, sanitize.Terminal(e.Error))
	}
	return nil
}

func (r *askRun) answerApproval(req models.ToolApprovalRequestEvent) {
	ios := r.ios
	title := approval.Title(req)
	if !r.json {
		if r.isTTY {
			fmt.Fprintln(ios.ErrOut)
		}
		fmt.Fprintf(ios.ErrOut, "Approval requested: %s\n", title)
		if agent := approval.AgentRequest(req.AgentName, "to run "+title); agent != "" {
			fmt.Fprintf(ios.ErrOut, "  %s\n", agent)
		}
		for _, arg := range approval.Arguments(req.Arguments) {
			fmt.Fprintf(ios.ErrOut, "  %s\n", arg)
		}
	}
	r.asked[req.ApprovalID] = title
	decision := r.approveDecision
	wider, widerLabel, canWiden := approval.WiderApproval(req)
	if decision == models.ApproveSession && canWiden {
		decision = wider
	}
	if r.prompt != nil {
		if r.ended[req.ApprovalID] {
			return
		}
		promptText := "[y] approve once / [d] show all arguments / [N] reject: "
		if canWiden {
			promptText = "[y] approve once / [a] " + strings.ToLower(widerLabel[:1]) + widerLabel[1:] + " / [d] show all arguments / [N] reject: "
		}
		wait := r.waitForLines(r.prompt, req.ApprovalID)
		defer wait.stop()
		line, ok := wait.readLine(promptText)
		for ok && strings.EqualFold(strings.TrimSpace(line), "d") {
			fmt.Fprintf(ios.ErrOut, "All arguments of %s:\n", title)
			for _, arg := range approval.AllArguments(req.Arguments) {
				fmt.Fprintf(ios.ErrOut, "  %s\n", arg)
			}
			line, ok = wait.readLine(promptText)
		}
		if !ok {
			return
		}
		switch strings.ToLower(strings.TrimSpace(line)) {
		case "y", "yes":
			decision = models.ApproveOnce
		case "a":
			if canWiden {
				decision = wider
			} else {
				decision = models.RejectApproval
			}
		default:
			decision = models.RejectApproval
		}
	}
	if r.prompt == nil && r.failOnApproval {
		r.approvalRequired = exitcodes.Newf(exitcodes.ApprovalRequired,
			"tool call %q needed approval, so ask rejected it; rerun on a terminal, or with --approve=once, --approve=session, or --approve=reject", title)
	}
	result, err := r.client.DecideApproval(r.ctx, req.ApprovalID, decision)
	switch {
	case r.ctx.Err() != nil:
	case err == nil:
		if result.Continuation != nil {
			r.continuation = result.Continuation
		}
		r.fromSaved = false
	case api.IsNoLongerWaiting(err):
		r.fromSaved = false
		if !r.json {
			fmt.Fprintf(ios.ErrOut, "%s: %s\n", approval.NoLongerWaiting, title)
		}
	default:
		if r.approvalErr == nil {
			r.approvalErr = apiErrorToExit(err, "cannot send the approval decision")
		}
		r.cancelStream()
	}
}

func (r *askRun) answerQuestions(req models.ToolQuestionRequestEvent) {
	ios, id := r.ios, req.QuestionRequestID
	title := question.Title(req)
	r.asked[id] = title
	r.questions[id] = req
	if !r.json && r.isTTY {
		fmt.Fprintln(ios.ErrOut)
	}
	form := req.Elicitation != nil
	if agent := approval.AgentRequest(req.AgentName, "your answer"); !r.json && agent != "" {
		fmt.Fprintln(ios.ErrOut, agent)
	}
	if !r.json && form {
		fmt.Fprintf(ios.ErrOut, "%s\n  %s\n", question.Asker(req), sanitize.Line(req.Elicitation.Message))
	}
	var wait *lineWait
	if r.questionPrompt != nil {
		if r.ended[id] {
			return
		}
		wait = r.waitForLines(r.questionPrompt, id)
		defer wait.stop()
	}
	// A value that the server refuses asks the form again, with the reason.
	var result models.QuestionAnswersResult
	var err error
	for {
		answers := question.Unanswered(req)
		declined := false
		for i, q := range req.Questions {
			if !r.json {
				switch {
				case !form:
					fmt.Fprintf(ios.ErrOut, "Question: %s\n  %s\n", sanitize.Line(q.Header), sanitize.Line(q.Question))
				case q.Description != nil:
					fmt.Fprintf(ios.ErrOut, "Question: %s\n  %s\n", sanitize.Line(q.Question), sanitize.Line(*q.Description))
				default:
					fmt.Fprintf(ios.ErrOut, "Question: %s\n", sanitize.Line(q.Question))
				}
				for n, option := range q.Options {
					fmt.Fprintf(ios.ErrOut, "  %d. %s\n", n+1, question.Option(q, option))
				}
			}
			if wait == nil {
				continue
			}
			choose := "choose an option"
			if q.MultiSelect {
				choose = "choose one or more options, such as 1,3"
			}
			// A required form field with no default takes no empty answer.
			empty := ""
			switch {
			case len(q.Defaults) > 0 && form && q.Optional:
				empty = " / [Enter] keep " + question.Kept(q) + " / [" + question.Skip + "] leave it empty"
			case len(q.Defaults) > 0:
				empty = " / [Enter] keep " + question.Kept(q)
			case !form:
				empty = " / [Enter] no answer"
			case q.Optional:
				empty = " / [Enter] leave it empty"
			}
			prompt := fmt.Sprintf("[1-%d] %s / type your own answer%s: ", len(q.Options), choose, empty)
			switch {
			case form && q.Input != nil:
				prompt = "type " + question.Expected(*q.Input) + empty + ": "
			case form:
				prompt = fmt.Sprintf("[1-%d] %s%s: ", len(q.Options), choose, empty)
			}
			for !declined {
				line, ok := wait.readLine(prompt)
				if !ok {
					return
				}
				// Input that ended declines a form, as an approval prompt
				// rejects.
				if form && wait.eof {
					declined = true
					break
				}
				answers[i] = question.Parse(q, line, form)
				if !form || q.Optional || answers[i].Value != "" || len(answers[i].OptionLabels) > 0 {
					break
				}
				// A separate prompt, so that no value of the field declines.
				line, ok = wait.readLine("  This field needs a value. [Enter] answer it / [d] decline the form: ")
				if !ok {
					return
				}
				declined = wait.eof || strings.EqualFold(strings.TrimSpace(line), "d")
			}
			if declined {
				break
			}
		}
		// A form that no one answers here, or that the user declined, is
		// declined: the server takes no note in place of its values. The user
		// declines at a prompt of its own, so no value of a field declines.
		reply := models.QuestionAnswers{Answers: answers}
		declined = declined || (form && wait == nil)
		if form && wait != nil && !declined {
			line, ok := wait.readLine("[Enter] send the form / [d] decline: ")
			if !ok {
				return
			}
			declined = wait.eof || strings.EqualFold(strings.TrimSpace(line), "d")
		}
		if declined {
			reply = models.QuestionAnswers{Decline: true}
		}
		result, err = r.client.AnswerQuestions(r.ctx, id, reply)
		var apiErr *api.OnyxAPIError
		if !form || declined || !errors.As(err, &apiErr) || apiErr.StatusCode != http.StatusBadRequest || r.ctx.Err() != nil {
			break
		}
		fmt.Fprintf(ios.ErrOut, "The form does not accept these answers: %s\nAnswer the form again.\n", sanitize.Line(apiErr.Detail))
	}
	switch {
	case r.ctx.Err() != nil:
	case err == nil:
		// Only the run's own "no answer" makes the run fail; an answer that
		// another client gave first does not.
		if r.questionPrompt == nil && r.failOnQuestion {
			r.questionUnanswered = exitcodes.Newf(exitcodes.QuestionUnanswered,
				"the agent asked %q, and ask answered that no one can answer; rerun on a terminal to answer, add the answer to your question, or use --questions=skip", title)
		}
		if result.Continuation != nil {
			r.continuation = result.Continuation
		}
		r.fromSaved = false
	case api.IsNoLongerWaiting(err):
		r.fromSaved = false
		if !r.json {
			fmt.Fprintf(ios.ErrOut, "%s: %s\n", approval.NoLongerWaiting, title)
		}
	default:
		if r.approvalErr == nil {
			r.approvalErr = apiErrorToExit(err, "cannot send the answers")
		}
		r.cancelStream()
	}
}

// lineWait waits for the lines that answer the prompts of one request, while
// the run keeps the events that arrive and notices when the request ends.
type lineWait struct {
	r      *askRun
	prompt *terminalPrompt
	id     string
	events <-chan models.StreamEvent
	// resolved delivers the outcome that another client gave the request
	// after the stream stopped.
	resolved <-chan models.StreamEvent
	ctx      context.Context
	stop     context.CancelFunc
	// eof: the input ended before the last line that readLine returned.
	eof bool
}

func (r *askRun) waitForLines(prompt *terminalPrompt, id string) *lineWait {
	ctx, stop := context.WithCancel(r.ctx)
	return &lineWait{r: r, prompt: prompt, id: id, events: r.ch, ctx: ctx, stop: stop}
}

// readLine shows promptText and returns the line typed after it. It reports
// false when the run is interrupted, or when the server or another client
// ends the request first; then nothing is sent for the request.
func (w *lineWait) readLine(promptText string) (string, bool) {
	r, p := w.r, w.prompt
	fmt.Fprint(r.ios.ErrOut, promptText)
	for {
		if !p.reading {
			p.readLine <- w.id
			p.reading = true
		}
		select {
		case <-r.ctx.Done():
			// A running stream's owner stops its response; a waiting
			// response keeps the request for another client.
			r.undecided = true
			return "", false
		case event, ok := <-w.events:
			if !ok {
				// The stream stopped for the answers; the prompt still waits.
				w.events = nil
				w.resolved = watchSavedOutcome(w.ctx, r.client, r.sessionID, w.id)
				continue
			}
			r.deferred = append(r.deferred, event)
			if id := resolvedRequestID(event); id != "" {
				r.ended[id] = true
			}
			if r.ended[w.id] {
				fmt.Fprintln(r.ios.ErrOut)
				return "", false
			}
		case resolved := <-w.resolved:
			r.deferred = append(r.deferred, resolved)
			r.ended[w.id] = true
			r.fromSaved = false
			fmt.Fprintln(r.ios.ErrOut)
			return "", false
		case line := <-p.lines:
			p.reading = false
			if line.requestID != w.id {
				fmt.Fprint(r.ios.ErrOut, promptText)
				continue
			}
			w.eof = line.eof
			return line.text, true
		}
	}
}

func resolvedRequestID(event models.StreamEvent) string {
	switch e := event.(type) {
	case models.ToolApprovalResolvedEvent:
		return e.ApprovalID
	case models.ToolQuestionResolvedEvent:
		return e.QuestionRequestID
	}
	return ""
}

// continueResponse decides how the response goes on after ch closed: after
// the last complete batch of its stream, on the stream that a decision or
// the status names, or as the saved session shows. It reports false when the
// run reads nothing more.
func (r *askRun) continueResponse() (bool, error) {
	// The stream closed before its stop, for example when the server's
	// buffer for it ended.
	interrupted := !r.gotStop && !r.unavailable && r.responseID != 0
	if (!r.awaiting && !r.unavailable && !interrupted) || r.approvalErr != nil || r.lastErr != nil || r.ctx.Err() != nil {
		return false, nil
	}
	// The response continues on the stream that a decision named.
	// Otherwise the status names the stream that continues it, for example
	// after a decision while the response still ran.
	next := r.continuation
	r.continuation = nil
	if next != nil && next.StreamID == r.streamID {
		next = nil
	}
	if next == nil && interrupted && !r.fromSaved && r.cursor > r.resumedFrom {
		// The stream continues after its last complete batch.
		r.resumedFrom = r.cursor
		r.ch = r.client.ResumeChatStream(r.streamCtx, r.sessionID, &r.streamID, r.cursor)
		return true, nil
	}
	if next == nil {
		followed, err := api.FollowResponse(r.ctx, r.client, r.sessionID, r.responseID, r.streamID)
		if r.ctx.Err() != nil {
			return false, nil
		}
		if err != nil {
			return false, fmt.Errorf("cannot follow the response after the answers: %w", err)
		}
		next = followed
	}
	if next != nil {
		r.streamID = next.StreamID
		r.ch = r.client.ResumeChatStream(r.streamCtx, r.sessionID, &r.streamID, 0)
		r.cursor, r.resumedFrom = 0, 0
		r.replaying, r.fromSaved = true, false
		r.gotStop, r.awaiting, r.unavailable = false, false, false
		return true, nil
	}
	if r.fromSaved {
		return false, exitcodes.New(exitcodes.General, "the response did not continue after the answers; open the chat to see it")
	}
	detail, err := r.client.GetChatSession(r.ctx, r.sessionID)
	if r.ctx.Err() != nil {
		return false, nil
	}
	if err != nil {
		return false, fmt.Errorf("cannot load the response after the answers: %w", err)
	}
	events, differs := savedResponseEvents(detail, r.responseID, r.answer.String())
	if differs {
		fmt.Fprintln(r.ios.ErrOut, "warning: the saved answer differs from the text shown; open the chat to see all of it")
	}
	r.deferred = append(r.deferred, events...)
	if len(r.deferred) == 0 {
		return false, exitcodes.New(exitcodes.General, "the response did not continue after the answers; open the chat to see it")
	}
	saved := make(chan models.StreamEvent)
	close(saved)
	r.ch = saved
	r.cursor, r.resumedFrom = 0, 0
	r.replaying, r.fromSaved = false, true
	r.gotStop, r.awaiting, r.unavailable = false, false, false
	return true, nil
}

// result finishes the output, the run's one exit, and returns followErr or
// the run's exit after the conversation is ready, naming a new chat.
func (r *askRun) result(followErr error) error {
	if !r.json {
		r.ow.Finish()
	}
	if followErr != nil {
		return followErr
	}
	if r.approvalErr != nil {
		return r.approvalErr
	}
	if r.ctx.Err() != nil {
		if r.awaiting && r.undecided {
			return exitcodes.New(exitcodes.ApprovalPending,
				"interrupted while the response waits for your answer; it still waits, and another Onyx client can answer it")
		}
		return nil
	}
	if r.lastErr != nil {
		return r.lastErr
	}
	if !r.gotStop {
		return exitcodes.New(exitcodes.General, "stream ended unexpectedly")
	}
	if r.sessionID != "" {
		readyCtx, readyCancel := context.WithTimeout(r.ctx, 30*time.Second)
		defer readyCancel()
		if err := api.WaitForChatSessionIdle(readyCtx, r.client, r.sessionID); err != nil {
			return fmt.Errorf("cannot confirm conversation readiness: %w", err)
		}
	}
	nameChatSession(r.ctx, r.ios, r.client, r.sessionID)
	if r.approvalRequired != nil {
		return r.approvalRequired
	}
	return r.questionUnanswered
}

// savedResponseEvents renders the saved response responseID as the events
// that ask has not shown: the rest of its text after shown, its own approval
// requests and questions and their outcomes, its stop and its error. differs reports saved
// text that does not start with shown.
func savedResponseEvents(detail *models.ChatSessionDetailResponse, responseID int, shown string) (events []models.StreamEvent, differs bool) {
	assistant := 0
	for _, message := range detail.Messages {
		if message.MessageType != "assistant" {
			continue
		}
		if message.MessageID == responseID && assistant < len(detail.Packets) {
			// The saved packets render the response as a replay does, so the
			// text that ask showed is their prefix.
			var saved strings.Builder
			// Like a stream, ask shows only the response's own requests.
			requested := map[string]bool{}
			var packets []models.StreamEvent
			for _, packet := range detail.Packets[assistant] {
				switch e := parser.ParseStreamLine(string(packet)).(type) {
				case models.MessageDeltaEvent:
					saved.WriteString(e.Content)
				case models.ToolApprovalRequestEvent:
					if e.AgentName == "" {
						requested[e.ApprovalID] = true
						packets = append(packets, e)
					}
				case models.ToolApprovalResolvedEvent:
					if requested[e.ApprovalID] {
						packets = append(packets, e)
					}
				case models.ToolQuestionRequestEvent, models.ToolQuestionResolvedEvent:
					packets = append(packets, e)
				case models.StopEvent:
					packets = append(packets, e)
				}
			}
			if rest, ok := strings.CutPrefix(saved.String(), shown); !ok {
				differs = true
			} else if rest != "" {
				events = append(events, models.MessageDeltaEvent{Content: rest})
			}
			events = append(events, packets...)
			if message.Error != nil {
				events = append(events, models.ErrorEvent{Error: *message.Error})
			}
		}
		assistant++
	}
	return events, differs
}

type promptLine struct {
	requestID string
	text      string
	// eof: the input ended before the line.
	eof bool
}

// terminalPrompt reads the answers to approval and question prompts. One reader serves
// every prompt and reads a line only when a prompt asks for one, so a prompt
// that the stream ended leaves no reader behind. Each line answers only the
// request whose prompt asked for it, and only input typed after that prompt
// showed.
type terminalPrompt struct {
	lines    chan promptLine
	readLine chan string
	// reading is set from a request for a line until the line arrives.
	reading bool
}

// newTerminalPrompt starts the reader of reader; terminal, when it is a
// file, drops input typed before a prompt showed.
func newTerminalPrompt(ctx context.Context, reader *bufio.Reader, terminal *os.File) *terminalPrompt {
	p := &terminalPrompt{lines: make(chan promptLine), readLine: make(chan string, 1)}
	go func() {
		for {
			var requestID string
			select {
			case requestID = <-p.readLine:
			case <-ctx.Done():
				return
			}
			_, _ = reader.Discard(reader.Buffered())
			if terminal != nil {
				iostreams.DiscardPendingInput(terminal)
			}
			line, err := reader.ReadString('\n')
			select {
			case p.lines <- promptLine{requestID, strings.TrimRight(line, "\r\n"), err != nil && line == ""}:
			case <-ctx.Done():
				return
			}
		}
	}()
	return p
}

// watchSavedOutcome reads the saved session after each change of its
// approvals version, and delivers the outcome of the approval request or
// question request id once an answer that another client sent shows there.
func watchSavedOutcome(ctx context.Context, client *api.Client, sessionID, id string) <-chan models.StreamEvent {
	resolved := make(chan models.StreamEvent, 1)
	go func() {
		version := ""
		for {
			select {
			case <-ctx.Done():
				return
			case <-time.After(api.StatusPollInterval):
			}
			status, err := client.ChatSessionStatus(ctx, sessionID)
			if err != nil || status.ApprovalsVersion == version {
				continue
			}
			detail, err := client.GetChatSession(ctx, sessionID)
			if err != nil {
				continue
			}
			version = detail.ApprovalsVersion
			for _, packets := range detail.Packets {
				for _, packet := range packets {
					if !bytes.Contains(packet, []byte("_resolved")) {
						continue
					}
					if event := parser.ParseStreamLine(string(packet)); resolvedRequestID(event) == id {
						resolved <- event
						return
					}
				}
			}
		}
	}()
	return resolved
}

// nameChatSession asks the backend to title the session. The server only titles
// on request, so without this a one-shot ask stays "New Chat" in the sidebar.
// It runs after the answer is flushed so the naming LLM call never delays output.
func nameChatSession(ctx context.Context, ios *iostreams.IOStreams, client *api.Client, sessionID string) {
	if sessionID == "" {
		return
	}
	if _, err := client.RenameChatSession(ctx, sessionID, nil); err != nil && ctx.Err() == nil {
		fmt.Fprintf(ios.ErrOut, "warning: could not name chat session: %s\n", sanitize.Terminal(err.Error()))
	}
}

func resolveQuestion(ios *iostreams.IOStreams, args []string, prompt string) (string, error) {
	hasArg := len(args) > 0
	hasPrompt := prompt != ""
	hasStdin := !ios.IsStdinTTY

	if hasArg && hasPrompt {
		return "", exitcodes.New(exitcodes.BadRequest, "specify the question as an argument or --prompt, not both")
	}

	var stdinContent string
	if hasStdin {
		const maxStdinBytes = 10 * 1024 * 1024 // 10MB
		data, err := io.ReadAll(io.LimitReader(ios.In, maxStdinBytes))
		if err != nil {
			return "", fmt.Errorf("failed to read stdin: %w", err)
		}
		stdinContent = strings.TrimSpace(string(data))
	}

	switch {
	case hasArg && stdinContent != "":
		return args[0] + "\n\n" + stdinContent, nil
	case hasArg:
		return args[0], nil
	case hasPrompt && stdinContent != "":
		return prompt + "\n\n" + stdinContent, nil
	case hasPrompt:
		return prompt, nil
	case stdinContent != "":
		return stdinContent, nil
	default:
		return "", exitcodes.New(exitcodes.BadRequest, "no question provided\n  Usage: onyx-cli ask \"your question\"\n  Or:    echo \"context\" | onyx-cli ask --prompt \"your question\"")
	}
}
