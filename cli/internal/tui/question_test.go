package tui

import (
	"context"
	"encoding/json"
	"errors"
	"reflect"
	"strings"
	"testing"

	tea "charm.land/bubbletea/v2"

	"github.com/charmbracelet/x/ansi"
	"github.com/onyx-dot-app/onyx/cli/internal/api"
	"github.com/onyx-dot-app/onyx/cli/internal/config"
	"github.com/onyx-dot-app/onyx/cli/internal/models"
)

func (c *decidingClient) AnswerQuestions(_ context.Context, questionRequestID string, answers models.QuestionAnswers) (models.QuestionAnswersResult, error) {
	c.answers = append(c.answers, answers)
	answered := c.answered
	if answered == nil {
		answered = []string{questionRequestID}
	}
	return models.QuestionAnswersResult{QuestionRequestID: questionRequestID, AnsweredQuestionRequestIDs: answered, Continuation: c.continuation}, c.err
}

func questionRequest(id string, headers ...string) models.ToolQuestionRequestEvent {
	if len(headers) == 0 {
		headers = []string{"Scope"}
	}
	request := models.ToolQuestionRequestEvent{QuestionRequestID: id, ToolCallID: "call-" + id}
	for _, header := range headers {
		request.Questions = append(request.Questions, models.ToolQuestion{
			ID:       strings.ToLower(header),
			Header:   header,
			Question: "Which " + strings.ToLower(header) + "?",
			Options: []models.ToolQuestionOption{
				{Label: header + " A", Description: "The first choice."},
				{Label: header + " B", Description: "The second choice."},
			},
		})
	}
	return request
}

func cardEntry(t *testing.T, m Model, id string) string {
	t.Helper()
	for _, e := range m.viewport.entries {
		if e.kind == entryCard && e.cardID == id {
			return stripANSI(e.rendered)
		}
	}
	t.Fatalf("no entry for request %s", id)
	return ""
}

func TestQuestionCardAnswersWithAnOption(t *testing.T) {
	client := &decidingClient{}
	m, ch := streamingModel(client)
	m = receive(t, m, ch, questionRequest("q1"))
	card := cardEntry(t, m, "q1")
	for _, want := range []string{"Question: Scope", "Which scope?", "> 1. Scope A: The first choice.", "2. Scope B: The second choice.", "Other: type your own answer"} {
		if !strings.Contains(card, want) {
			t.Fatalf("card lacks %q:\n%s", want, card)
		}
	}

	m, _ = press(t, m, tea.KeyPressMsg{Code: tea.KeyDown})
	m, cmd := press(t, m, tea.KeyPressMsg{Code: tea.KeyEnter})
	if !strings.Contains(cardEntry(t, m, "q1"), "Sending your answer") {
		t.Fatal("card does not show the answer in flight")
	}
	m = decide(t, m, cmd)
	want := []models.QuestionAnswers{{Answers: []models.ToolQuestionAnswer{{QuestionID: "scope", OptionLabels: []string{"Scope B"}}}}}
	if !reflect.DeepEqual(client.answers, want) {
		t.Fatalf("answers = %+v, want %+v", client.answers, want)
	}
	if got := cardEntry(t, m, "q1"); got != "● Answered: Scope: Scope B" {
		t.Fatalf("record = %q", got)
	}
	if !m.isStreaming || m.activeQuestion() >= 0 {
		t.Fatal("the answer must close the card for input and keep the stream")
	}
	m = receive(t, m, ch, models.ToolQuestionResolvedEvent{QuestionRequestID: "q1", Outcome: "answered", AnsweredVia: "card", Answers: want[0].Answers})
	if got := cardEntry(t, m, "q1"); got != "● Answered: Scope: Scope B" || len(m.questions) != 0 {
		t.Fatalf("resolved packet changed the record: %q", got)
	}
}

func TestQuestionCardStepsThroughItsQuestionsAndTakesAnOwnAnswer(t *testing.T) {
	client := &decidingClient{}
	m, ch := streamingModel(client)
	m = receive(t, m, ch, questionRequest("q1", "Scope", "Region"))
	if !strings.Contains(cardEntry(t, m, "q1"), "Question 1 of 2: Scope") {
		t.Fatalf("card = %s", cardEntry(t, m, "q1"))
	}
	m, cmd := press(t, m, tea.KeyPressMsg{Code: tea.KeyEnter})
	if cmd != nil || len(client.answers) != 0 {
		t.Fatal("the first answer of two must not send")
	}
	card := cardEntry(t, m, "q1")
	if !strings.Contains(card, "Question 2 of 2: Region") || !strings.Contains(card, "Scope: Scope A") {
		t.Fatalf("card does not show the next question and the earlier answer:\n%s", card)
	}

	m, _ = press(t, m, tea.KeyPressMsg{Code: tea.KeyDown})
	m, _ = press(t, m, tea.KeyPressMsg{Code: tea.KeyDown})
	m, cmd = press(t, m, tea.KeyPressMsg{Code: tea.KeyEnter})
	if cmd != nil || !strings.Contains(cardEntry(t, m, "q1"), "Type your answer and press enter") {
		t.Fatalf("Other does not ask for an answer:\n%s", cardEntry(t, m, "q1"))
	}
	m.input.textInput.SetValue("EU only")
	m, cmd = press(t, m, tea.KeyPressMsg{Code: tea.KeyEnter})
	m = decide(t, m, cmd)
	want := []models.QuestionAnswers{{Answers: []models.ToolQuestionAnswer{
		{QuestionID: "scope", OptionLabels: []string{"Scope A"}},
		{QuestionID: "region", UserNote: "EU only"},
	}}}
	if !reflect.DeepEqual(client.answers, want) || m.input.textInput.Value() != "" {
		t.Fatalf("answers = %+v, draft = %q", client.answers, m.input.textInput.Value())
	}
	if got := cardEntry(t, m, "q1"); got != "● Answered: Scope: Scope A; Region: EU only" {
		t.Fatalf("record = %q", got)
	}
}

func TestTypedReplyAnswersTheQuestionsThatTheServerAnswered(t *testing.T) {
	client := &decidingClient{answered: []string{"q1", "q2"}}
	m, ch := streamingModel(client)
	m = receive(t, m, ch, models.MessageIDEvent{ReservedAgentMessageID: 2})
	m = receive(t, m, ch, questionRequest("q1"))
	m = receive(t, m, ch, questionRequest("q2", "Region"))
	m.input.textInput.SetValue("Only Ana and Raj")

	m, cmd := press(t, m, tea.KeyPressMsg{Code: tea.KeyEnter})
	m = decide(t, m, cmd)
	if want := []models.QuestionAnswers{{Message: "Only Ana and Raj"}}; !reflect.DeepEqual(client.answers, want) {
		t.Fatalf("answers = %+v, want %+v", client.answers, want)
	}
	for id, title := range map[string]string{"q1": "Scope", "q2": "Region"} {
		if got := cardEntry(t, m, id); got != "● Answered in the chat: "+title+"\n❯ Only Ana and Raj" {
			t.Fatalf("record of %s = %q", id, got)
		}
	}
	m = receive(t, m, ch, models.ToolQuestionResolvedEvent{QuestionRequestID: "q1", Outcome: "answered", AnsweredVia: "message", Message: "Only Ana and Raj"})
	if got := cardEntry(t, m, "q1"); got != "● Answered in the chat: Scope\n❯ Only Ana and Raj" {
		t.Fatalf("record = %q", got)
	}
}

func TestTypedReplyLeavesTheQuestionsThatTheServerDidNotAnswer(t *testing.T) {
	client := &decidingClient{}
	m, ch := streamingModel(client)
	m = receive(t, m, ch, models.MessageIDEvent{ReservedAgentMessageID: 2})
	m = receive(t, m, ch, questionRequest("q1"))
	m = receive(t, m, ch, questionRequest("q2", "Region"))
	m.input.textInput.SetValue("Only Ana")

	m, cmd := press(t, m, tea.KeyPressMsg{Code: tea.KeyEnter})
	m = decide(t, m, cmd)
	if got := cardEntry(t, m, "q1"); got != "● Answered in the chat: Scope\n❯ Only Ana" {
		t.Fatalf("record of q1 = %q", got)
	}
	if active := m.activeQuestion(); active < 0 || m.questions[active].request.QuestionRequestID != "q2" {
		t.Fatalf("q2 must still wait for an answer: %+v", m.questions)
	}
	if !strings.Contains(cardEntry(t, m, "q2"), "> 1. Region A") {
		t.Fatalf("q2 card = %q", cardEntry(t, m, "q2"))
	}
}

func TestTypedReplyWhileAnApprovalWaitsKeepsTheDraft(t *testing.T) {
	client := &decidingClient{err: &api.OnyxAPIError{StatusCode: 409, ErrorCode: api.ErrorCodeApprovalPending, Detail: "Approve or reject"}}
	m, ch := streamingModel(client)
	m = receive(t, m, ch, questionRequest("q1"))
	m.input.textInput.SetValue("Only Ana")
	m, cmd := press(t, m, tea.KeyPressMsg{Code: tea.KeyEnter})
	m = decide(t, m, cmd)
	if m.input.textInput.Value() != "Only Ana" || len(m.questions) != 1 || m.activeQuestion() != 0 {
		t.Fatalf("the refused reply must keep the draft and the card: draft=%q", m.input.textInput.Value())
	}
	if last := m.viewport.entries[len(m.viewport.entries)-1]; !strings.Contains(last.content, "Approve or reject the tool call first") {
		t.Fatalf("no warning, last entry %q", last.content)
	}
}

func TestApprovalTakesInputBeforeAQuestion(t *testing.T) {
	client := &decidingClient{}
	m, ch := streamingModel(client)
	m = receive(t, m, ch, approvalRequest("a1"))
	m = receive(t, m, ch, questionRequest("q1"))
	if !strings.Contains(cardEntry(t, m, "q1"), "Waits for the request above") {
		t.Fatal("the question must wait for the approval")
	}
	m, cmd := press(t, m, tea.KeyPressMsg{Code: tea.KeyEnter})
	m = decide(t, m, cmd)
	if len(client.decisions) != 1 || len(client.answers) != 0 {
		t.Fatalf("decisions = %v, answers = %v", client.decisions, client.answers)
	}
	if !strings.Contains(cardEntry(t, m, "q1"), "> 1. Scope A") {
		t.Fatal("the question did not become active after the decision")
	}
}

func TestStoppedQuestionShowsNotAnswered(t *testing.T) {
	m, ch := streamingModel(&decidingClient{})
	m = receive(t, m, ch, questionRequest("q1"))
	if !strings.Contains(cardEntry(t, m, "q1"), "esc stop the response") {
		t.Fatal("a running response that asks can be stopped")
	}
	m = receive(t, m, ch, models.ToolQuestionResolvedEvent{QuestionRequestID: "q1", Outcome: "cancelled"})
	if got := cardEntry(t, m, "q1"); got != "● Not answered: Scope" {
		t.Fatalf("record = %q", got)
	}
}

func TestQuestionAnsweredElsewhereShowsNoLongerWaiting(t *testing.T) {
	client := &decidingClient{err: &api.OnyxAPIError{StatusCode: 409, ErrorCode: "CONFLICT", Detail: "already answered"}}
	m, ch := streamingModel(client)
	m = receive(t, m, ch, questionRequest("q1"))
	m, cmd := press(t, m, tea.KeyPressMsg{Code: tea.KeyEnter})
	m = decide(t, m, cmd)
	if got := cardEntry(t, m, "q1"); got != "● No longer waiting: Scope" {
		t.Fatalf("record = %q", got)
	}
}

func questionSession(t *testing.T, request models.ToolQuestionRequestEvent) *models.ChatSessionDetailResponse {
	t.Helper()
	packet, err := json.Marshal(request)
	if err != nil {
		t.Fatal(err)
	}
	var obj map[string]any
	if err := json.Unmarshal(packet, &obj); err != nil {
		t.Fatal(err)
	}
	obj["type"] = "tool_question_request"
	return &models.ChatSessionDetailResponse{
		ChatSessionID: waitingSessionID,
		Messages: []models.ChatMessageDetail{
			{MessageID: 1, MessageType: "user", Message: "draft the report"},
			{MessageID: 2, MessageType: "assistant", Message: "One question first."},
		},
		Packets: [][]json.RawMessage{{
			savedPacket(t, map[string]any{"type": "message_delta", "content": "One question first."}),
			savedPacket(t, obj),
			savedPacket(t, map[string]any{"type": "stop", "stop_reason": "awaiting_user"}),
		}},
	}
}

func TestQuestionThatParksTheResponseFollowsTheContinuationAfterTheAnswer(t *testing.T) {
	client := &resumingClient{running: make(chan models.StreamEvent, 8)}
	m, ch := streamingModel(client)
	session := waitingSessionID
	m.chatSessionID = &session
	m.viewport.startAgent()
	m = receive(t, m, ch, models.MessageIDEvent{ReservedAgentMessageID: 2})
	m = receive(t, m, ch, models.MessageDeltaEvent{Content: "One question first."})
	m = receive(t, m, ch, questionRequest("q1"))
	reason := models.StopReasonAwaitingUser
	m = receive(t, m, ch, models.StopEvent{StopReason: &reason})
	if strings.Contains(cardEntry(t, m, "q1"), "esc stop the response") {
		t.Fatal("the card offers Stop for a response that waits")
	}
	updated, _ := m.Update(StreamDoneMsg{Channel: ch})
	updated, _ = updated.(Model).Update(sessionReadyMsg{sessionID: waitingSessionID, channel: ch})
	m = updated.(Model)
	if m.isStreaming || m.activeQuestion() != 0 {
		t.Fatal("the card is not actionable after the stream stopped")
	}

	client.continuation = &models.ChatStream{StreamID: 3, ResponseIDs: []int{2}}
	m, cmd := press(t, m, tea.KeyPressMsg{Code: tea.KeyEnter})
	m, _ = run(t, m, cmd)
	if len(client.requests) != 1 || *client.requests[0].streamID != 3 || client.requests[0].cursor != 0 || m.streamCh != client.running {
		t.Fatalf("requests = %+v, want stream 3 from cursor 0", client.requests)
	}
	answered := models.ToolQuestionResolvedEvent{QuestionRequestID: "q1", Outcome: "answered", AnsweredVia: "card", Answers: []models.ToolQuestionAnswer{{QuestionID: "scope", OptionLabels: []string{"Scope A"}}}}
	for _, event := range []models.StreamEvent{
		models.StreamCursorEvent{StreamID: 3},
		models.MessageIDEvent{ReservedAgentMessageID: 2},
		models.MessageDeltaEvent{Content: "One question first."},
		questionRequest("q1"),
		answered,
		models.ReplayEndEvent{},
		answered,
		models.MessageDeltaEvent{Content: "Drafted."},
	} {
		m = receive(t, m, client.running, event)
	}
	view := stripANSI(m.viewport.view(40))
	if strings.Count(view, "One question first.") != 1 || !strings.Contains(view, "Drafted.") || strings.Count(view, "Answered: Scope: Scope A") != 1 || len(m.questions) != 0 {
		t.Fatalf("the continuation does not replace the response once:\n%s", view)
	}
}

func TestResumingASessionThatWaitsForAnAnswerShowsTheQuestion(t *testing.T) {
	client := &resumingClient{stops: make(chan int, 1)}
	m := NewModel(config.DefaultConfig(), client)
	m, _ = run(t, m, func() tea.Msg { return SessionResumedMsg{Detail: questionSession(t, questionRequest("q1"))} })
	if !strings.Contains(cardEntry(t, m, "q1"), "> 1. Scope A") {
		t.Fatal("the waiting question cannot be answered")
	}
	for _, key := range []tea.KeyPressMsg{{Code: tea.KeyEscape}, {Code: 'c', Mod: tea.ModCtrl}} {
		updated, cmd := m.handleKey(key)
		m = updated.(Model)
		if cmd != nil || m.stopRequested {
			t.Fatalf("%s acted on a waiting response", key.String())
		}
	}

	saved := questionSession(t, questionRequest("q1"))
	saved.Packets[0] = append(saved.Packets[0][:2],
		savedPacket(t, map[string]any{"type": "tool_question_resolved", "question_request_id": "q1", "outcome": "answered", "answered_via": "message", "message": "Only Ana"}))
	m = m.showSavedRequests(saved.ApprovalsVersion, readSavedRequests(saved))
	if got := cardEntry(t, m, "q1"); got != "● Answered in the chat: Scope\n❯ Only Ana" || len(m.questions) != 0 {
		t.Fatalf("record = %q", got)
	}
}

func TestResumingASessionShowsTheRecordOfAnAnsweredQuestion(t *testing.T) {
	saved := questionSession(t, questionRequest("q1"))
	saved.Packets[0] = append(saved.Packets[0][:2],
		savedPacket(t, map[string]any{"type": "tool_question_resolved", "question_request_id": "q1", "outcome": "answered", "answered_via": "message", "message": "Only Ana"}),
		savedPacket(t, map[string]any{"type": "stop", "stop_reason": "finished"}))
	m := NewModel(config.DefaultConfig(), &resumingClient{})
	m, _ = run(t, m, func() tea.Msg { return SessionResumedMsg{Detail: saved} })
	if got := cardEntry(t, m, "q1"); got != "● Answered in the chat: Scope\n❯ Only Ana" || len(m.questions) != 0 {
		t.Fatalf("record = %q", got)
	}
	view := stripANSI(m.viewport.view(40))
	if strings.Index(view, "Only Ana") > strings.Index(view, "One question first.") {
		t.Fatalf("the record does not come before the response's text:\n%s", view)
	}
}

func TestALateReplyOfAnotherChatLeavesTheCardsAndDraftAlone(t *testing.T) {
	for _, err := range []error{nil, errors.New("timeout")} {
		m := NewModel(config.DefaultConfig(), &resumingClient{})
		other := "other-session"
		m.chatSessionID = &other
		m.questions = []questionCard{{request: questionRequest("q9"), sending: true}}
		entries := len(m.viewport.entries)
		updated, _ := m.handleQuestionsAnswered(questionsAnsweredMsg{
			sessionID: waitingSessionID,
			requestID: "q1",
			answers:   models.QuestionAnswers{Message: "Only Ana"},
			err:       err,
		})
		got := updated.(Model)
		if card := got.questions[0]; !card.sending || card.decided != "" {
			t.Fatalf("err=%v changed the other chat's card: %+v", err, card)
		}
		if got.input.textInput.Value() != "" {
			t.Fatalf("err=%v put the reply in the other chat's input: %q", err, got.input.textInput.Value())
		}
		for _, entry := range got.viewport.entries[entries:] {
			if entry.kind != entryCard {
				t.Fatalf("err=%v showed a line in the other chat: %q", err, entry.content)
			}
		}
	}
}

func TestQuestionCardWrapsLongChoices(t *testing.T) {
	request := questionRequest("q1")
	for _, option := range []models.ToolQuestionOption{
		{Label: "Scope A", Description: strings.Repeat("word ", 30) + "end"},
		{Label: "A", Description: "abcdefghijklmnopqrstuvwxyz0123456"},
	} {
		request.Questions[0].Options[0] = option
		for _, selected := range []int{0, 1} {
			card := stripANSI(renderQuestionCard(questionCard{request: request, selected: selected, moved: true}, true, false, 40))
			choices, _, _ := strings.Cut(card, "Other:")
			if strings.Contains(choices, "…") || !strings.Contains(strings.Join(strings.Fields(choices), ""), strings.Join(strings.Fields(option.Description), "")) {
				t.Fatalf("a choice is cut off:\n%s", card)
			}
			for _, line := range strings.Split(card, "\n") {
				if ansi.StringWidth(line) > 39 {
					t.Fatalf("line wider than the terminal: %q", line)
				}
			}
		}
	}
}

func TestQuestionCardStripsHostileContent(t *testing.T) {
	m, ch := streamingModel(&decidingClient{})
	request := questionRequest("q1")
	request.Questions[0].Header = "Sco\x1b]52;c;ZWNobyBoaQ==\x07pe"
	request.Questions[0].Question = "Which\x1b[2J scope?\rnow"
	request.Questions[0].Options[0].Label = "A\x1b]8;;https://evil\x1b\\"
	m = receive(t, m, ch, request)
	var rendered string
	for _, e := range m.viewport.entries {
		if e.kind == entryCard {
			rendered = e.rendered
		}
	}
	for _, injected := range []string{"\x1b]52;", "\x1b]8;", "\x1b[2J", "\x07", "\r"} {
		if strings.Contains(rendered, injected) {
			t.Fatalf("card keeps the injected sequence %q: %q", injected, rendered)
		}
	}
}

func TestTypedOptionNumberChoosesTheOption(t *testing.T) {
	client := &decidingClient{}
	m, ch := streamingModel(client)
	m = receive(t, m, ch, questionRequest("q1", "Scope", "Region"))
	m.input.textInput.SetValue("2")
	m, cmd := press(t, m, tea.KeyPressMsg{Code: tea.KeyEnter})
	if cmd != nil || len(client.answers) != 0 || m.input.textInput.Value() != "" {
		t.Fatalf("a typed option number must answer the step, not send a reply: answers=%+v", client.answers)
	}
	m.input.textInput.SetValue("7")
	m, cmd = press(t, m, tea.KeyPressMsg{Code: tea.KeyEnter})
	decide(t, m, cmd)
	want := []models.QuestionAnswers{{Message: "7"}}
	if !reflect.DeepEqual(client.answers, want) {
		t.Fatalf("answers = %+v, want %+v", client.answers, want)
	}
	if got := m.questions[0].answers; !reflect.DeepEqual(got, []models.ToolQuestionAnswer{{QuestionID: "scope", OptionLabels: []string{"Scope B"}}}) {
		t.Fatalf("step answers = %+v", got)
	}
}

func TestOwnAnswerKeepsALeadingSlash(t *testing.T) {
	client := &decidingClient{}
	m, ch := streamingModel(client)
	m = receive(t, m, ch, questionRequest("q1"))
	m, _ = press(t, m, tea.KeyPressMsg{Code: tea.KeyUp})
	for range 2 {
		m, _ = press(t, m, tea.KeyPressMsg{Code: tea.KeyDown})
	}
	m, _ = press(t, m, tea.KeyPressMsg{Code: tea.KeyEnter})
	m.input.textInput.SetValue("/var/log")
	m, cmd := press(t, m, tea.KeyPressMsg{Code: tea.KeyEnter})
	decide(t, m, cmd)
	want := []models.QuestionAnswers{{Answers: []models.ToolQuestionAnswer{{QuestionID: "scope", UserNote: "/var/log"}}}}
	if !reflect.DeepEqual(client.answers, want) {
		t.Fatalf("answers = %+v, want %+v", client.answers, want)
	}
}

func TestOwnAnswerThatNamesACommandIsTheAnswer(t *testing.T) {
	client := &decidingClient{}
	m, ch := streamingModel(client)
	m = receive(t, m, ch, questionRequest("q1"))
	for range 2 {
		m, _ = press(t, m, tea.KeyPressMsg{Code: tea.KeyDown})
	}
	m, _ = press(t, m, tea.KeyPressMsg{Code: tea.KeyEnter})
	m.splashShown = true
	m.input.textInput.Focus()
	updated, _ := m.Update(tea.PasteMsg{Content: "/qui"})
	m = updated.(Model)
	if m.input.textInput.Value() != "/qui" || m.input.menuVisible {
		t.Fatal("the command menu opened for a pasted answer after Other")
	}
	m, _ = press(t, m, tea.KeyPressMsg{Code: 't', Text: "t"})
	if m.input.menuVisible {
		t.Fatal("the command menu opened for an answer after Other")
	}
	m.input.textInput.SetValue("/quit")
	m, cmd := press(t, m, tea.KeyPressMsg{Code: tea.KeyEnter})
	decide(t, m, cmd)
	want := []models.QuestionAnswers{{Answers: []models.ToolQuestionAnswer{{QuestionID: "scope", UserNote: "/quit"}}}}
	if !reflect.DeepEqual(client.answers, want) {
		t.Fatalf("answers = %+v, want %+v", client.answers, want)
	}
}

func TestBackgroundAgentRequestDoesNotBlockTheQuestion(t *testing.T) {
	client := &decidingClient{}
	m, ch := streamingModel(client)
	m = receive(t, m, ch, agentRequest("b1"))
	m = receive(t, m, ch, questionRequest("q1"))
	if !strings.Contains(cardEntry(t, m, "q1"), "> 1. Scope A") {
		t.Fatalf("the question waits for a background agent's request:\n%s", cardEntry(t, m, "q1"))
	}
	m, cmd := press(t, m, tea.KeyPressMsg{Code: tea.KeyEnter})
	decide(t, m, cmd)
	if len(client.answers) != 1 || len(client.decisions) != 0 {
		t.Fatalf("answers = %+v, decisions = %v", client.answers, client.decisions)
	}
}

func TestRepeatedEnterWhileTheAnswerIsSentDoesNotDecideABackgroundRequest(t *testing.T) {
	client := &decidingClient{}
	m, ch := streamingModel(client)
	m = receive(t, m, ch, agentRequest("b1"))
	m = receive(t, m, ch, questionRequest("q1"))
	m, _ = press(t, m, tea.KeyPressMsg{Code: tea.KeyEnter})
	if !m.questions[0].sending {
		t.Fatal("the answer is not being sent")
	}
	m, cmd := press(t, m, tea.KeyPressMsg{Code: tea.KeyEnter})
	if cmd != nil || m.approvals[0].sending != "" {
		t.Fatalf("a second enter decided the background request")
	}
}

func TestAnswerAfterOtherDoesNotDecideABackgroundRequest(t *testing.T) {
	client := &decidingClient{}
	m, ch := streamingModel(client)
	m = receive(t, m, ch, agentRequest("b1"))
	m = receive(t, m, ch, questionRequest("q1"))
	for range 2 {
		m, _ = press(t, m, tea.KeyPressMsg{Code: tea.KeyDown})
	}
	m, _ = press(t, m, tea.KeyPressMsg{Code: tea.KeyEnter})
	m, cmd := press(t, m, tea.KeyPressMsg{Code: 'a', Text: "a"})
	if cmd != nil {
		decide(t, m, cmd)
	}
	if len(client.decisions) != 0 || m.approvals[0].sending != "" {
		t.Fatalf("typing an answer decided the background request: %v", client.decisions)
	}
}

var noteDescription = "A note for the owner"

func formRequest(id string) models.ToolQuestionRequestEvent {
	return models.ToolQuestionRequestEvent{
		QuestionRequestID: id,
		ToolCallID:        "call-" + id,
		Elicitation:       &models.ElicitationPrompt{ServerName: "Google Workspace · Gmail", Message: "Send a message to Ann"},
		Questions: []models.ToolQuestion{
			{ID: "approval_choice", Header: "Approval ch…", Question: "Approval choice", Options: []models.ToolQuestionOption{{Label: "Allow once"}, {Label: "Deny"}}},
			{ID: "note", Header: "Note", Question: "Note", Description: &noteDescription, Input: &models.ToolQuestionInput{Type: "string"}},
		},
	}
}

func TestAFormCardSendsAFieldAsItsValue(t *testing.T) {
	client := &decidingClient{}
	m, ch := streamingModel(client)
	m = receive(t, m, ch, formRequest("f1"))
	card := cardEntry(t, m, "f1")
	for _, want := range []string{"Google Workspace · Gmail asks for your input", "Send a message to Ann", "Question 1 of 2: Approval choice", "Decline"} {
		if !strings.Contains(card, want) {
			t.Fatalf("card lacks %q:\n%s", want, card)
		}
	}
	// A field with no description shows its title once, not its short header.
	if strings.Contains(card, "Approval ch…") || strings.Count(card, "Approval choice") != 1 {
		t.Fatalf("the field's title shows once:\n%s", card)
	}
	if strings.Contains(card, "Other") {
		t.Fatalf("a form offers no Other answer:\n%s", card)
	}

	m, _ = press(t, m, tea.KeyPressMsg{Code: tea.KeyEnter})
	m.input.textInput.SetValue(" Thanks ")
	m, cmd := press(t, m, tea.KeyPressMsg{Code: tea.KeyEnter})
	decide(t, m, cmd)
	want := []models.QuestionAnswers{{Answers: []models.ToolQuestionAnswer{
		{QuestionID: "approval_choice", OptionLabels: []string{"Allow once"}},
		{QuestionID: "note", Value: " Thanks "},
	}}}
	if !reflect.DeepEqual(client.answers, want) {
		t.Fatalf("answers = %+v, want %+v", client.answers, want)
	}
}

func TestAFormCardDeclines(t *testing.T) {
	client := &decidingClient{}
	m, ch := streamingModel(client)
	m = receive(t, m, ch, formRequest("f1"))

	m, _ = press(t, m, tea.KeyPressMsg{Code: tea.KeyDown})
	m, _ = press(t, m, tea.KeyPressMsg{Code: tea.KeyDown})
	m, cmd := press(t, m, tea.KeyPressMsg{Code: tea.KeyEnter})
	m = decide(t, m, cmd)

	if want := []models.QuestionAnswers{{Decline: true}}; !reflect.DeepEqual(client.answers, want) {
		t.Fatalf("answers = %+v, want %+v", client.answers, want)
	}
	if got := cardEntry(t, m, "f1"); got != "● Declined: Approval ch…, Note" {
		t.Fatalf("record = %q", got)
	}
}

func TestAFormFieldShowsItsDescriptionUnderItsTitle(t *testing.T) {
	m, ch := streamingModel(&decidingClient{})
	m = receive(t, m, ch, formRequest("f1"))
	m, _ = press(t, m, tea.KeyPressMsg{Code: tea.KeyEnter})
	card := cardEntry(t, m, "f1")
	for _, want := range []string{"Question 2 of 2: Note", "A note for the owner"} {
		if !strings.Contains(card, want) {
			t.Fatalf("card lacks %q:\n%s", want, card)
		}
	}
}

func TestAFormMultiSelectFieldTakesSeveralOptions(t *testing.T) {
	client := &decidingClient{}
	m, ch := streamingModel(client)
	request := formRequest("f1")
	request.Questions = []models.ToolQuestion{{ID: "labels", Header: "Labels", Question: "Labels", MultiSelect: true, Options: []models.ToolQuestionOption{{Label: "bug"}, {Label: "ui"}, {Label: "docs"}}}}
	m = receive(t, m, ch, request)
	if card := cardEntry(t, m, "f1"); !strings.Contains(card, "numbers such as 1,3") {
		t.Fatalf("the card does not say that it takes several options:\n%s", card)
	}
	m.input.textInput.SetValue("1,3")
	m, cmd := press(t, m, tea.KeyPressMsg{Code: tea.KeyEnter})
	decide(t, m, cmd)
	want := []models.QuestionAnswers{{Answers: []models.ToolQuestionAnswer{{QuestionID: "labels", OptionLabels: []string{"bug", "docs"}}}}}
	if !reflect.DeepEqual(client.answers, want) {
		t.Fatalf("answers = %+v, want %+v", client.answers, want)
	}
}

func TestAnOptionalFormChoiceCanBeSkipped(t *testing.T) {
	client := &decidingClient{}
	m, ch := streamingModel(client)
	request := formRequest("f1")
	request.Questions = []models.ToolQuestion{{ID: "priority", Header: "Priority", Question: "Priority", Optional: true, Options: []models.ToolQuestionOption{{Label: "High"}, {Label: "Low"}}}}
	m = receive(t, m, ch, request)
	if card := cardEntry(t, m, "f1"); !strings.Contains(card, "Skip") {
		t.Fatalf("an optional choice offers no Skip:\n%s", card)
	}
	for range 2 {
		m, _ = press(t, m, tea.KeyPressMsg{Code: tea.KeyDown})
	}
	m, cmd := press(t, m, tea.KeyPressMsg{Code: tea.KeyEnter})
	decide(t, m, cmd)
	want := []models.QuestionAnswers{{Answers: []models.ToolQuestionAnswer{{QuestionID: "priority"}}}}
	if !reflect.DeepEqual(client.answers, want) {
		t.Fatalf("answers = %+v, want %+v", client.answers, want)
	}
}

func TestATypedFormFieldOwnsTheDraft(t *testing.T) {
	client := &decidingClient{}
	m, ch := streamingModel(client)
	m = receive(t, m, ch, agentRequest("b1"))
	request := formRequest("f1")
	request.Questions = request.Questions[1:]
	m = receive(t, m, ch, request)
	m.splashShown = true
	m.input.textInput.Focus()

	m, cmd := press(t, m, tea.KeyPressMsg{Code: 'y', Text: "y"})
	if cmd != nil {
		decide(t, m, cmd)
	}
	if len(client.decisions) != 0 || m.approvals[0].sending != "" {
		t.Fatalf("typing a value decided the background request: %v", client.decisions)
	}
	m.input.textInput.SetValue("")
	m, _ = press(t, m, tea.KeyPressMsg{Code: '/', Text: "/"})
	if m.input.menuVisible {
		t.Fatal("the command menu opened for a value")
	}
	m.input.textInput.SetValue("/quit")
	m, cmd = press(t, m, tea.KeyPressMsg{Code: tea.KeyEnter})
	decide(t, m, cmd)
	want := []models.QuestionAnswers{{Answers: []models.ToolQuestionAnswer{{QuestionID: "note", Value: "/quit"}}}}
	if !reflect.DeepEqual(client.answers, want) {
		t.Fatalf("answers = %+v, want %+v", client.answers, want)
	}
}

func TestAFormMessageWraps(t *testing.T) {
	m, ch := streamingModel(&decidingClient{})
	m.viewport.setWidth(30)
	request := formRequest("f1")
	request.Elicitation.Message = "Send a message to Ann about the quarterly report draft"
	m = receive(t, m, ch, request)
	card := cardEntry(t, m, "f1")
	if !strings.Contains(card, "report draft") {
		t.Fatalf("the message is cut:\n%s", card)
	}
}

func TestARequiredTypedFormFieldShowsItsFormatAndDeclinesOnlyFromDecline(t *testing.T) {
	client := &decidingClient{}
	m, ch := streamingModel(client)
	request := formRequest("f1")
	m.viewport.setWidth(120)
	request.Questions = []models.ToolQuestion{
		{ID: "due", Header: "Due", Question: "Due", Input: &models.ToolQuestionInput{Type: "string", Format: "date"}},
		{ID: "start", Header: "Start", Question: "Start", Input: &models.ToolQuestionInput{Type: "string", Format: "date-time"}},
	}
	m = receive(t, m, ch, request)
	if card := cardEntry(t, m, "f1"); !strings.Contains(card, "YYYY-MM-DD, such as 2026-12-10") {
		t.Fatalf("the card does not show the date format:\n%s", card)
	}

	m, cmd := press(t, m, tea.KeyPressMsg{Code: tea.KeyEnter})
	if cmd != nil || len(client.answers) != 0 || len(m.questions) != 1 || m.questions[0].step != 0 {
		t.Fatalf("enter with no value answered or declined the form: %+v", client.answers)
	}

	m.input.textInput.SetValue("2026-12-10")
	m, _ = press(t, m, tea.KeyPressMsg{Code: tea.KeyEnter})
	if card := cardEntry(t, m, "f1"); !strings.Contains(card, "RFC 3339 with an offset, such as 2026-12-10T15:00:00-08:00") {
		t.Fatalf("the card does not show the date-time format:\n%s", card)
	}
	m, _ = press(t, m, tea.KeyPressMsg{Code: tea.KeyDown})
	m, cmd = press(t, m, tea.KeyPressMsg{Code: tea.KeyEnter})
	decide(t, m, cmd)
	if want := []models.QuestionAnswers{{Decline: true}}; !reflect.DeepEqual(client.answers, want) {
		t.Fatalf("answers = %+v, want %+v", client.answers, want)
	}
}

func draftFormRequest() models.ToolQuestionRequestEvent {
	request := formRequest("f1")
	request.Questions = []models.ToolQuestion{
		{ID: "title", Header: "Title", Question: "Title", Optional: true, Input: &models.ToolQuestionInput{Type: "string"}},
		{ID: "note", Header: "Note", Question: "Note", Input: &models.ToolQuestionInput{Type: "string"}},
	}
	return request
}

func TestSkipWithADraftSendsTheFieldWithNoValue(t *testing.T) {
	client := &decidingClient{}
	m, ch := streamingModel(client)
	m = receive(t, m, ch, draftFormRequest())

	m.input.textInput.SetValue("Draft title")
	m, _ = press(t, m, tea.KeyPressMsg{Code: tea.KeyDown})
	m, _ = press(t, m, tea.KeyPressMsg{Code: tea.KeyEnter})
	if m.input.textInput.Value() != "" {
		t.Fatalf("the skipped field's draft stays: %q", m.input.textInput.Value())
	}
	m.input.textInput.SetValue("Thanks")
	m, cmd := press(t, m, tea.KeyPressMsg{Code: tea.KeyEnter})
	decide(t, m, cmd)
	want := []models.QuestionAnswers{{Answers: []models.ToolQuestionAnswer{
		{QuestionID: "title"},
		{QuestionID: "note", Value: "Thanks"},
	}}}
	if !reflect.DeepEqual(client.answers, want) {
		t.Fatalf("answers = %+v, want %+v", client.answers, want)
	}
}

func TestDeclineWithADraftDeclinesTheForm(t *testing.T) {
	client := &decidingClient{}
	m, ch := streamingModel(client)
	request := draftFormRequest()
	request.Questions = request.Questions[1:]
	m = receive(t, m, ch, request)

	m.input.textInput.SetValue("Draft note")
	m, _ = press(t, m, tea.KeyPressMsg{Code: tea.KeyDown})
	m, cmd := press(t, m, tea.KeyPressMsg{Code: tea.KeyEnter})
	decide(t, m, cmd)
	if want := []models.QuestionAnswers{{Decline: true}}; !reflect.DeepEqual(client.answers, want) {
		t.Fatalf("answers = %+v, want %+v", client.answers, want)
	}
	if m.input.textInput.Value() != "" {
		t.Fatalf("the declined form's draft stays: %q", m.input.textInput.Value())
	}
}

func TestAFormCardStartsOnItsDefaults(t *testing.T) {
	client := &decidingClient{}
	m, ch := streamingModel(client)
	m.viewport.setWidth(120)
	request := formRequest("f1")
	request.Questions[0].Defaults = []string{"Deny"}
	request.Questions[1].Optional = true
	request.Questions[1].Defaults = []string{"Thanks"}
	m = receive(t, m, ch, request)
	if card := cardEntry(t, m, "f1"); !strings.Contains(card, "> 2. Deny (default)") {
		t.Fatalf("the card does not start on its default:\n%s", card)
	}
	m, _ = press(t, m, tea.KeyPressMsg{Code: tea.KeyEnter})
	if card := cardEntry(t, m, "f1"); !strings.Contains(card, "> Value: enter keeps Thanks") || !strings.Contains(card, "Skip") {
		t.Fatalf("the field does not start on its default:\n%s", card)
	}
	m, cmd := press(t, m, tea.KeyPressMsg{Code: tea.KeyEnter})
	decide(t, m, cmd)
	want := []models.QuestionAnswers{{Answers: []models.ToolQuestionAnswer{
		{QuestionID: "approval_choice", OptionLabels: []string{"Deny"}},
		{QuestionID: "note", Value: "Thanks"},
	}}}
	if !reflect.DeepEqual(client.answers, want) {
		t.Fatalf("answers = %+v, want %+v", client.answers, want)
	}
}

func TestAnOptionalFormFieldWithADefaultCanBeSkipped(t *testing.T) {
	client := &decidingClient{}
	m, ch := streamingModel(client)
	request := formRequest("f1")
	request.Questions = request.Questions[1:]
	request.Questions[0].Optional = true
	request.Questions[0].Defaults = []string{"Thanks"}
	m = receive(t, m, ch, request)
	m, _ = press(t, m, tea.KeyPressMsg{Code: tea.KeyDown})
	m, cmd := press(t, m, tea.KeyPressMsg{Code: tea.KeyEnter})
	decide(t, m, cmd)
	want := []models.QuestionAnswers{{Answers: []models.ToolQuestionAnswer{{QuestionID: "note"}}}}
	if !reflect.DeepEqual(client.answers, want) {
		t.Fatalf("answers = %+v, want %+v", client.answers, want)
	}
}

func TestAMultiSelectFieldKeepsAllItsDefaults(t *testing.T) {
	request := formRequest("f1")
	request.Questions = []models.ToolQuestion{{ID: "labels", Header: "Labels", Question: "Labels", MultiSelect: true, Defaults: []string{"ui", "docs"}, Options: []models.ToolQuestionOption{{Label: "bug"}, {Label: "ui"}, {Label: "docs"}}}}
	for _, tc := range []struct {
		keys []tea.KeyPressMsg
		want []string
	}{
		{nil, []string{"ui", "docs"}},
		{[]tea.KeyPressMsg{{Code: tea.KeyUp}}, []string{"bug"}},
	} {
		client := &decidingClient{}
		m, ch := streamingModel(client)
		m.viewport.setWidth(120)
		m = receive(t, m, ch, request)
		if card := cardEntry(t, m, "f1"); tc.keys == nil && (!strings.Contains(card, "> 2. ui (default)") || !strings.Contains(card, "enter keeps ui, docs")) {
			t.Fatalf("the card does not start on its defaults:\n%s", card)
		}
		for _, key := range tc.keys {
			m, _ = press(t, m, key)
		}
		m, cmd := press(t, m, tea.KeyPressMsg{Code: tea.KeyEnter})
		decide(t, m, cmd)
		want := []models.QuestionAnswers{{Answers: []models.ToolQuestionAnswer{{QuestionID: "labels", OptionLabels: tc.want}}}}
		if !reflect.DeepEqual(client.answers, want) {
			t.Fatalf("after %v: answers = %+v, want %+v", tc.keys, client.answers, want)
		}
	}
}

func TestEachStepStartsOnItsDefault(t *testing.T) {
	client := &decidingClient{err: errors.New("timeout")}
	m, ch := streamingModel(client)
	request := formRequest("f1")
	request.Questions[0].Defaults = []string{"Deny"}
	request.Questions[1] = models.ToolQuestion{ID: "priority", Header: "Priority", Question: "Priority", Defaults: []string{"Low"}, Options: []models.ToolQuestionOption{{Label: "High"}, {Label: "Low"}}}
	m = receive(t, m, ch, request)
	m, _ = press(t, m, tea.KeyPressMsg{Code: tea.KeyUp})
	m, _ = press(t, m, tea.KeyPressMsg{Code: tea.KeyEnter})
	if card := cardEntry(t, m, "f1"); !strings.Contains(card, "> 2. Low (default)") {
		t.Fatalf("the second step does not start on its default:\n%s", card)
	}
	m, _ = press(t, m, tea.KeyPressMsg{Code: tea.KeyUp})
	m, cmd := press(t, m, tea.KeyPressMsg{Code: tea.KeyEnter})
	m = decide(t, m, cmd)
	if card := cardEntry(t, m, "f1"); !strings.Contains(card, "> 2. Deny (default)") {
		t.Fatalf("the card that starts again does not start on its default:\n%s", card)
	}
}

func TestARestoredQuestionStartsOnItsDefault(t *testing.T) {
	request := questionRequest("q1")
	request.Questions[0].Defaults = []string{"Scope B"}
	m := NewModel(config.DefaultConfig(), &resumingClient{stops: make(chan int, 1)})
	m, _ = run(t, m, func() tea.Msg { return SessionResumedMsg{Detail: questionSession(t, request)} })
	if card := cardEntry(t, m, "q1"); !strings.Contains(card, "> 2. Scope B: The second choice. (default)") {
		t.Fatalf("the restored question does not start on its default:\n%s", card)
	}
}

func TestAgentQuestionNamesTheAgentAndItsAnswerReadsTheStatus(t *testing.T) {
	asks := map[string]any{"type": "tool_question_request", "question_request_id": "q1", "tool_call_id": "spawn", "agent_name": "triage",
		"questions": []any{map[string]any{"id": "scope", "header": "Scope", "question": "Which scope?", "options": []any{map[string]any{"label": "Small", "description": ""}}}}}
	resolved := map[string]any{"type": "tool_question_resolved", "question_request_id": "q1", "outcome": "answered", "answered_via": "card"}
	client := &pollingClient{
		resumingClient: &resumingClient{},
		statuses:       []models.ChatSessionStatus{{ApprovalsVersion: "v2"}},
		sessions: map[string]*models.ChatSessionDetailResponse{
			"v1": agentSession(t, "v1", asks),
			"v2": agentSession(t, "v2", asks, resolved),
		},
	}
	m := NewModel(config.DefaultConfig(), client)
	updated, _ := m.Update(SessionResumedMsg{Detail: client.sessions["v1"], Status: models.ChatSessionStatus{ApprovalsVersion: "v1"}})
	m = updated.(Model)
	if card := cardEntry(t, m, "q1"); !strings.Contains(card, "triage wants your answer") {
		t.Fatalf("the card does not name its agent:\n%s", card)
	}

	// The answer continues the agent without a stream, so status reads show
	// its outcome.
	m, cmd := press(t, m, tea.KeyPressMsg{Code: tea.KeyEnter})
	_, cmd = run(t, m, cmd)
	polled := false
	for _, msg := range messages(t, cmd) {
		if _, ok := msg.(approvalsPollMsg); ok {
			polled = true
		}
	}
	if !polled {
		t.Fatal("the answer to an agent's question does not read the status")
	}
}

func TestTypedTextIsNotAnAnswerToABackgroundAgentsQuestion(t *testing.T) {
	client := &decidingClient{}
	m, _ := streamingModel(client)
	m.isStreaming = false
	background := questionRequest("b1")
	background.AgentName = "triage"
	m.questions = []questionCard{{request: background}}
	m.renderCards()
	m.input.textInput.SetValue("Next question")
	m, cmd := press(t, m, tea.KeyPressMsg{Code: tea.KeyEnter})
	submitted := ""
	for _, msg := range messages(t, cmd) {
		if submit, ok := msg.(submitMsg); ok {
			submitted = submit.text
		}
	}
	if m.questions[0].sending || len(client.answers) != 0 || submitted != "Next question" {
		t.Fatalf("typed text did not go to the chat: answers %+v, submitted %q", client.answers, submitted)
	}

	// The chat's own question takes typed text before the agent's.
	m.questions = append(m.questions, questionCard{request: questionRequest("q1")})
	if active := m.activeQuestion(); active != 1 {
		t.Fatalf("active = %d, want the chat's own question", active)
	}
}

func TestAnOtherAnswerStaysWithItsQuestionWhenAChatQuestionTakesTheInput(t *testing.T) {
	client := &decidingClient{}
	m, _ := streamingModel(client)
	m.splashShown = true
	m.input.textInput.Focus()
	background := questionRequest("b1")
	background.AgentName = "triage"
	m.questions = []questionCard{{request: background}}
	m.renderCards()
	for range 2 {
		m, _ = press(t, m, tea.KeyPressMsg{Code: tea.KeyDown})
	}
	m, _ = press(t, m, tea.KeyPressMsg{Code: tea.KeyEnter})
	m, _ = press(t, m, tea.KeyPressMsg{Code: 'x', Text: "x"})

	m.questions = append(m.questions, questionCard{request: questionRequest("q1")})
	m.renderCards()
	m, cmd := press(t, m, tea.KeyPressMsg{Code: tea.KeyEnter})
	decide(t, m, cmd)
	want := []models.QuestionAnswers{{Answers: []models.ToolQuestionAnswer{{QuestionID: "scope", OptionLabels: []string{"Scope A"}}}}}
	if !reflect.DeepEqual(client.answers, want) {
		t.Fatalf("answers = %+v, want %+v", client.answers, want)
	}

	// The agent's card takes the input again, with its answer.
	m.questions = m.questions[:1]
	m, _ = press(t, m, tea.KeyPressMsg{Code: 'y', Text: "y"})
	m, cmd = press(t, m, tea.KeyPressMsg{Code: tea.KeyEnter})
	decide(t, m, cmd)
	want = append(want, models.QuestionAnswers{Answers: []models.ToolQuestionAnswer{{QuestionID: "scope", UserNote: "xy"}}})
	if !reflect.DeepEqual(client.answers, want) {
		t.Fatalf("answers = %+v, want %+v", client.answers, want)
	}
}

func TestABackgroundFormFieldTakesTextOnlyAfterEnter(t *testing.T) {
	client := &decidingClient{}
	m, _ := streamingModel(client)
	m.isStreaming = false
	m.splashShown = true
	m.input.textInput.Focus()
	request := formRequest("b1")
	request.Questions = request.Questions[1:]
	request.AgentName = "triage"
	m.questions = []questionCard{{request: request}}
	m.renderCards()

	m, _ = press(t, m, tea.KeyPressMsg{Code: 'h', Text: "h"})
	m, cmd := press(t, m, tea.KeyPressMsg{Code: tea.KeyEnter})
	submitted := ""
	for _, msg := range messages(t, cmd) {
		if submit, ok := msg.(submitMsg); ok {
			submitted = submit.text
		}
	}
	if len(client.answers) != 0 || submitted != "h" {
		t.Fatalf("typed text did not go to the chat: answers %+v, submitted %q", client.answers, submitted)
	}

	m.input.textInput.SetValue("")
	m, _ = press(t, m, tea.KeyPressMsg{Code: tea.KeyEnter})
	m, _ = press(t, m, tea.KeyPressMsg{Code: 'v', Text: "v"})
	m, cmd = press(t, m, tea.KeyPressMsg{Code: tea.KeyEnter})
	decide(t, m, cmd)
	want := []models.QuestionAnswers{{Answers: []models.ToolQuestionAnswer{{QuestionID: "note", Value: "v"}}}}
	if !reflect.DeepEqual(client.answers, want) {
		t.Fatalf("answers = %+v, want %+v", client.answers, want)
	}
}

func TestAFieldValueStaysWithItsCardWhenARootQuestionArrives(t *testing.T) {
	client := &decidingClient{}
	m, ch := streamingModel(client)
	m.splashShown = true
	m.input.textInput.Focus()
	request := formRequest("b1")
	request.Questions = request.Questions[1:]
	request.AgentName = "triage"
	m = receive(t, m, ch, request)
	m, _ = press(t, m, tea.KeyPressMsg{Code: tea.KeyEnter})
	for _, key := range "abc" {
		m, _ = press(t, m, tea.KeyPressMsg{Code: key, Text: string(key)})
	}

	m = receive(t, m, ch, questionRequest("q1"))
	if value := m.input.textInput.Value(); value != "" {
		t.Fatalf("the root question took the field's value %q", value)
	}
	m, cmd := press(t, m, tea.KeyPressMsg{Code: '2', Text: "2"})
	if cmd != nil {
		decide(t, m, cmd)
	}
	m, cmd = press(t, m, tea.KeyPressMsg{Code: tea.KeyEnter})
	decide(t, m, cmd)
	want := []models.QuestionAnswers{{Answers: []models.ToolQuestionAnswer{{QuestionID: "scope", OptionLabels: []string{"Scope B"}}}}}
	if !reflect.DeepEqual(client.answers, want) {
		t.Fatalf("answers = %+v, want %+v", client.answers, want)
	}
	if m.questions[0].draft != "abc" {
		t.Fatalf("the background card lost its value: %q", m.questions[0].draft)
	}
}

func TestAFieldValueGoesWithItsCardWhenAnotherClientAnswersIt(t *testing.T) {
	for _, background := range []bool{false, true} {
		client := &decidingClient{}
		m, ch := streamingModel(client)
		m.splashShown = true
		m.input.textInput.Focus()
		request := formRequest("f1")
		request.Questions = request.Questions[1:]
		if background {
			request.AgentName = "triage"
		}
		m = receive(t, m, ch, request)
		if background {
			m, _ = press(t, m, tea.KeyPressMsg{Code: tea.KeyEnter})
		}
		for _, key := range "abc" {
			m, _ = press(t, m, tea.KeyPressMsg{Code: key, Text: string(key)})
		}

		m = receive(t, m, ch, models.ToolQuestionResolvedEvent{QuestionRequestID: "f1", Outcome: models.QuestionOutcomeAnswered})
		next := formRequest("f2")
		next.Questions = next.Questions[1:]
		m = receive(t, m, ch, next)
		if value := m.input.textInput.Value(); value != "" {
			t.Fatalf("background=%v: the next form holds the answered form's value %q", background, value)
		}
		m, cmd := press(t, m, tea.KeyPressMsg{Code: tea.KeyEnter})
		if cmd != nil {
			decide(t, m, cmd)
		}
		if len(client.answers) != 0 {
			t.Fatalf("background=%v: the next form got answers %+v", background, client.answers)
		}
	}
}

func TestASkippedFieldDropsItsDraft(t *testing.T) {
	client := &decidingClient{}
	m, _ := streamingModel(client)
	m.isStreaming = false
	m.splashShown = true
	m.input.textInput.Focus()
	request := draftFormRequest()
	request.AgentName = "triage"
	m.questions = []questionCard{{request: request}}
	m.renderCards()

	m, _ = press(t, m, tea.KeyPressMsg{Code: tea.KeyEnter})
	for _, key := range "abc" {
		m, _ = press(t, m, tea.KeyPressMsg{Code: key, Text: string(key)})
	}
	m, _ = press(t, m, tea.KeyPressMsg{Code: tea.KeyEscape})
	m, _ = press(t, m, tea.KeyPressMsg{Code: tea.KeyDown})
	m, _ = press(t, m, tea.KeyPressMsg{Code: tea.KeyEnter})
	m, _ = press(t, m, tea.KeyPressMsg{Code: tea.KeyEnter})
	m, _ = press(t, m, tea.KeyPressMsg{Code: 'x', Text: "x"})
	m, cmd := press(t, m, tea.KeyPressMsg{Code: tea.KeyEnter})
	decide(t, m, cmd)
	want := []models.QuestionAnswers{{Answers: []models.ToolQuestionAnswer{{QuestionID: "title"}, {QuestionID: "note", Value: "x"}}}}
	if !reflect.DeepEqual(client.answers, want) {
		t.Fatalf("answers = %+v, want %+v", client.answers, want)
	}
}

func TestABackgroundFormFieldShowsItsDefault(t *testing.T) {
	m, _ := streamingModel(&decidingClient{})
	m.isStreaming = false
	request := formRequest("b1")
	request.Questions = request.Questions[1:]
	request.Questions[0].Defaults = []string{"Thanks"}
	request.AgentName = "triage"
	m.questions = []questionCard{{request: request}}
	m.renderCards()
	if card := cardEntry(t, m, "b1"); !strings.Contains(card, "Value: press enter to type it (default: Thanks)") {
		t.Fatalf("the field does not show its default:\n%s", card)
	}
	m, _ = press(t, m, tea.KeyPressMsg{Code: tea.KeyEnter})
	if card := cardEntry(t, m, "b1"); !strings.Contains(card, "Type the value, or press enter to keep Thanks") {
		t.Fatalf("the value prompt does not show the default:\n%s", card)
	}
}
