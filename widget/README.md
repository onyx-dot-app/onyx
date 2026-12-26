# Onyx Chat Widget

An embeddable, lightweight chat widget that brings AI-powered conversations to any website. Built with [Lit](https://lit.dev/) web components for maximum compatibility and minimal bundle size.

## Security Note

The widget runs in the browser, so whatever credential it holds is visible to the visitor. Pick one of the two modes below.

- **JWT passthrough** — the host page supplies the visitor's own identity-provider token, and each visitor acts as their own Onyx user. No shared secret goes in the page. Use this when the host page already signs the visitor in with the same IdP as Onyx. Single-tenant (self-hosted) deployments only. See [JWT passthrough](https://docs.onyx.app/deployment/configuration/website_widget#jwt-passthrough-self-hosted-only).
- **API key** — ⚠️ the key is visible in client-side code, so every visitor can use it. Create a service account key with no groups, restrict it to the widget's agent ("Restrict to Specific Agents"), and turn "Can Read Chat History" off. Make the agent public or share it with the service account, and set `agent-id` to the agent's ID. A key with no groups cannot search documents that only a group can read; add the key to a group only if every visitor may read that group's documents. Do not give the widget's agent the Open URL action. Set a workspace **Shared Budget**: per-user and group spending limits do not apply to an API key. A restricted key gets only the agent's internal search tool, so other actions, and the headers that `headersProvider` sends to them, do not apply.

## Features

- 🚀 **Lightweight** - ~100-150kb gzipped bundle
- 🎨 **Fully Customizable** - Colors, branding, and styling
- 📱 **Responsive** - Desktop popup, mobile fullscreen
- 🔒 **Shadow DOM Isolation** - No style conflicts with your site
- 💬 **Real-time Streaming** - Server-sent events (SSE) for fast responses
- 🌐 **Two Deployment Modes** - Cloud CDN or self-hosted
- ♿ **Markdown Support** - Rich text formatting in responses
- 💾 **Session Persistence** - Conversations survive page reloads
- 👍 **Copy and Feedback** - Copy an answer with its formatting; rate it with thumbs up or down
- ✅ **Approvals and Questions** - Approve or reject the agent's tool calls, and answer its questions on a card or in a typed message
- 🎯 **Two Display Modes** - Floating launcher or inline embed

## Quick Start

### Cloud Deployment (Recommended)

Add these two lines to your website:

```html
<!-- Load the widget -->
<script type="module" src="https://cdn.onyx.app/widget/1.3/dist/onyx-widget.js"></script>

<!-- Configure and display -->
<onyx-chat-widget
  backend-url="https://cloud.onyx.app/api"
  api-key="your_api_key_here"
  agent-id="42"
  mode="launcher"
>
</onyx-chat-widget>
```

Set `agent-id` to an agent that the key allows; without it, the widget uses the default agent. That's it! The widget will appear as a floating button in the bottom-right corner.

## How It Works

### Architecture Overview

```
┌─────────────────────────────────────────┐
│         Customer Website                │
│  ┌───────────────────────────────────┐  │
│  │  <onyx-chat-widget>               │  │
│  │  (Web Component)                  │  │
│  │  ┌─────────────────────────────┐  │  │
│  │  │    Shadow DOM               │  │  │
│  │  │  • Isolated styles          │  │  │
│  │  │  • UI components            │  │  │
│  │  │  • Message history          │  │  │
│  │  └─────────────────────────────┘  │  │
│  └───────────────────────────────────┘  │
└──────────────┬──────────────────────────┘
               │ API Calls (SSE)
               ▼
┌──────────────────────────────────────────┐
│         Onyx Backend                     │
│  • POST /api/chat/create-chat-session    │
│  • POST /api/chat/send-chat-message      │
│  • Streams responses via SSE             │
└──────────────────────────────────────────┘
```

### Technology Stack

- **Frontend Framework**: [Lit](https://lit.dev/) - Lightweight web components
- **Markdown Rendering**: [marked.js](https://marked.js.org/)
- **Build Tool**: [Vite](https://vitejs.dev/)
- **Styling**: CSS-in-JS with Shadow DOM isolation
- **API Communication**: Fetch API with SSE (Server-Sent Events)

### Component Structure

```
<onyx-chat-widget>
  └─ Shadow DOM
      ├─ Launcher Button (mode="launcher" only)
      └─ Chat Container
          ├─ Header
          │   ├─ Logo/Avatar
          │   ├─ Agent Name
          │   └─ Actions (Reset, Close)
          ├─ Disclaimer
          ├─ Messages
          │   ├─ User Messages
          │   ├─ Assistant Messages (with markdown)
          │   └─ Typing Indicator
          └─ Input Area
              ├─ Text Input
              ├─ Send Button
              └─ "Powered by Onyx" Footer
```

## Configuration Options

### Required Attributes

| Attribute     | Type   | Description                                                          |
| ------------- | ------ | -------------------------------------------------------------------- |
| `backend-url` | string | Your Onyx backend API URL (or set `VITE_WIDGET_BACKEND_URL` in .env) |
| `api-key`     | string | API key for authentication (or set `VITE_WIDGET_API_KEY` in .env). Omit it when you use a `tokenProvider` — see [Authentication](#authentication). |

**Note**: For cloud deployment, these must be provided as HTML attributes. For self-hosted deployment, they can be set in `.env` file during build and will be baked into the bundle.

### Optional Attributes

| Attribute          | Type   | Default       | Description                              |
| ------------------ | ------ | ------------- | ---------------------------------------- |
| `agent-id`         | number | `undefined`   | Specific agent/persona to use            |
| `agent-name`       | string | `"Assistant"` | Display name in header                   |
| `logo`             | string | Onyx logo     | URL to custom logo image                 |
| `primary-color`    | string  | `#1c1c1c`     | Primary brand color (buttons, accents)   |
| `background-color` | string  | `#e9e9e9`     | Widget background color                  |
| `text-color`       | string  | `#000000bf`   | Text color (75% opacity black)           |
| `mode`             | string  | `"launcher"`  | Display mode: `"launcher"` or `"inline"` |
| `include-citations`| boolean | `false`       | Include citation markers in responses    |
| `start-expanded`   | boolean | `false`       | Inline mode: show the full chat panel before the first message, instead of the compact input bar |

**Note**: These attributes must be provided as HTML attributes. Only `backend-url` and `api-key` can optionally be set via environment variables for self-hosted builds.

**Note on `include-citations`**: the attribute is a boolean flag, so its presence alone means `true`. `include-citations="false"` still turns citations **on**. Omit the attribute to turn them off.

Citations are off by default. While they are off, Onyx strips the citation markers from the answer text and sends no citation data, so the widget renders no source links. Add the bare attribute to get inline `[n]` markers and clickable source badges:

```html
<onyx-chat-widget backend-url="https://onyx.example.com/api" include-citations>
</onyx-chat-widget>
```

### Configuration Examples

**Basic Setup:**

```html
<onyx-chat-widget
  backend-url="https://cloud.onyx.app/api"
  api-key="on_abc123"
  agent-id="42"
>
</onyx-chat-widget>
```

**Full Customization:**

```html
<onyx-chat-widget
  backend-url="https://cloud.onyx.app/api"
  api-key="on_abc123"
  agent-id="42"
  agent-name="Support Bot"
  logo="https://yoursite.com/logo.png"
  primary-color="#FF6B35"
  background-color="#FFFFFF"
  text-color="#1A1A1A"
  mode="launcher"
>
</onyx-chat-widget>
```

**Inline Mode (Embedded):**

```html
<div style="width: 400px; height: 600px;">
  <onyx-chat-widget
    backend-url="https://cloud.onyx.app/api"
    api-key="on_abc123"
    agent-id="42"
    mode="inline"
  >
  </onyx-chat-widget>
</div>
```

## Authentication

The widget sends a bearer credential on every backend call. It gets that credential one of two ways.

### API key

Set the `api-key` attribute. The same key is used for every visitor, so all conversations run as one Onyx service account. Restrict the key to the widget's agent and turn its chat history off; otherwise any visitor can use other agents or read other visitors' chats. The history setting does not block reading a chat by its ID, so use `tokenProvider` when chats must stay separate between visitors.

### JWT passthrough (`tokenProvider`)

Assign a `tokenProvider` function and leave `api-key` off. The widget calls it before every request attempt, retries included, so the host controls expiry and refresh. Each visitor is a separate Onyx user, and per-user document permissions apply.

The stored transcript is scoped to the token subject, so a second person signing in on the same tab starts a fresh conversation instead of seeing the previous one.

```html
<onyx-chat-widget id="onyx-widget" backend-url="https://onyx.example.com/api">
</onyx-chat-widget>

<script type="module">
  const widget = document.getElementById("onyx-widget");
  widget.tokenProvider = async () => {
    const result = await msalInstance.acquireTokenSilent({
      scopes: ["api://onyx/.default"],
    });
    return result.accessToken;
  };
</script>
```

`tokenProvider` is a JavaScript property, not an HTML attribute, because attributes cannot hold functions. Assign it at any time — the widget reads the property when it sends a request, not when it mounts.

Onyx must be configured to accept these tokens. The setup, the required claims, and the CORS and provisioning caveats are in the [website widget docs](https://docs.onyx.app/deployment/configuration/website_widget#jwt-passthrough-self-hosted-only).

**Precedence**: when both are present, `tokenProvider` wins. When neither resolves to a credential, the widget shows an error instead of sending the request.

### Extra request headers (`headersProvider`)

Assign a `headersProvider` function to send more headers with each request. An Onyx tool can read a header with a `{{header.<Name>}}` template.

```html
<script type="module">
  const widget = document.getElementById("onyx-widget");
  widget.headersProvider = () => ({ "X-Visitor-Id": getVisitorId() });
</script>
```

The widget calls it before every request. It leaves out a header whose value is empty or not a string, and it does not let the function replace `Authorization` or `Content-Type`.

A key restricted to agents runs only the agent's internal search, and Onyx ignores these headers for it.

Any visitor can change a header that the page sets, so do not use one to control access. To lock a value to the signed-in visitor, set it in a server-side proxy such as [`examples/widget-proxy`](../examples/widget-proxy).

## Display Modes

### Launcher Mode (Default)

A floating button appears in the bottom-right corner. Clicking it opens a chat popup.

- **Desktop**: 400x600px popup above the button
- **Mobile (<768px)**: Full-screen overlay

```html
<onyx-chat-widget mode="launcher"></onyx-chat-widget>
```

### Inline Mode

The widget is embedded directly in your page layout. Perfect for dedicated support pages.

```html
<div class="chat-container">
  <onyx-chat-widget mode="inline"></onyx-chat-widget>
</div>
```

**CSS Tip**: The widget will fill its container's dimensions in inline mode. Give the container an explicit height; otherwise the panel grows with the conversation.

Before the first message, inline mode shows a compact input bar. Add `start-expanded` to show the full chat panel at the container's size from the start:

```html
<div style="height: 600px;">
  <onyx-chat-widget mode="inline" start-expanded></onyx-chat-widget>
</div>
```

## Keyboard Events

Key presses typed into the widget do not propagate to the host page (except Escape). The widget uses Shadow DOM, so a page-level handler sees `event.target` as `<onyx-chat-widget>`, not the text field. Without this, handlers that block Backspace outside text fields would also block it in the widget.

Handlers registered in the capture phase still run first. If such a handler blocks keys outside text fields, check `event.composedPath()[0]` instead of `event.target`.

## Development

### Prerequisites

- [Bun](https://bun.sh) 1.3+
- Access to Onyx backend API

### Setup

Dependencies for `widget/` are managed by the root bun workspace, so install
once at the repo root:

```bash
# From the repo root
bun install
```

Then, from `widget/`:

```bash
# Copy example env file (for self-hosted builds)
cp .env.example .env
```

### Development Server

```bash
bun run dev
```

Opens at `http://localhost:5173` with hot module replacement.

### Build Commands

```bash
# Cloud deployment (no config baked in)
bun run build:cloud

# Self-hosted deployment (config from .env)
bun run build:self-hosted

# Standard build (same as cloud)
bun run build
```

### Project Structure

```
widget/
├── src/
│   ├── index.ts                 # Entry point
│   ├── widget.ts                # Main component
│   ├── config/
│   │   ├── config.ts            # Configuration resolver
│   │   └── build-config.ts      # Build-time config injection
│   ├── services/
│   │   ├── api-service.ts       # API client (SSE streaming)
│   │   ├── approvals.ts         # Tool-call approval status and copy
│   │   ├── approval-card.ts     # Approval card template
│   │   ├── questions.ts         # The agent's questions: status and answers
│   │   ├── question-card.ts     # Question card template
│   │   └── stream-parser.ts     # SSE packet processor
│   ├── types/
│   │   ├── api-types.ts         # Backend packet types
│   │   └── widget-types.ts      # Widget configuration types
│   ├── styles/
│   │   ├── theme.ts             # Design tokens
│   │   ├── colors.ts            # Color system
│   │   └── widget-styles.ts     # Component styles
│   ├── utils/
│   │   └── storage.ts           # Session persistence
│   └── assets/
│       └── logo.ts              # Default Onyx logo (base64)
├── dist/                        # Build output
├── index.html
├── package.json
├── vite.config.ts
└── tsconfig.json
```

### Key Files

- **[src/widget.ts](src/widget.ts)** - Main Lit component with all UI logic
- **[src/services/api-service.ts](src/services/api-service.ts)** - Handles API calls and SSE streaming
- **[src/styles/widget-styles.ts](src/styles/widget-styles.ts)** - All CSS styles
- **[vite.config.ts](vite.config.ts)** - Build configuration (cloud vs self-hosted)

## API Integration

### Backend Endpoints Used

The widget communicates with these Onyx backend endpoints:

#### 1. Create Chat Session

```
POST /chat/create-chat-session
Content-Type: application/json
Authorization: Bearer YOUR_API_KEY

{
  "persona_id": 42  // Optional agent ID
}

Response:
{
  "chat_session_id": "uuid-here"
}
```

#### 2. Send Message (SSE Streaming)

```
POST /chat/send-chat-message
Content-Type: application/json
Authorization: Bearer YOUR_API_KEY

{
  "message": "User's question",
  "chat_session_id": "uuid-here",
  "parent_message_id": 123,  // null for first message
  "origin": "widget",
  "include_citations": false
}

Response: Server-Sent Events stream
{"type": "message_start"}
{"type": "message_delta", "content": "Hello"}
{"type": "message_delta", "content": " world!"}
{"type": "stop"}
```

#### 3. Tool Approvals and Questions

A response stops with `{"type": "stop", "stop_reason": "awaiting_user"}` when
it waits for the user. The widget shows a card for each request, and the
response continues on a new stream after the user replies.

```
POST /chat/approvals/{approval_id}/decision
{"decision": "approve_once"}        // or "approve_session", "reject"

Response:
{
  "approval_id": "uuid-here",
  "decision": "APPROVED",           // or "REJECTED"
  "decided_via": "USER",            // or "PRE_APPROVAL", "SESSION_GRANT", "POLICY"
  "continuation": {"stream_id": 9, "response_ids": [7]}  // null while more waits
}

POST /chat/question-requests/{question_request_id}/answers
{"answers": [{"question_id": "env", "option_labels": ["Staging"]}]}
// or {"answers": [{"question_id": "env", "user_note": "Both"}]}
// or {"message": "Use staging"}   // the text that the user typed in the chat

Response:
{
  "question_request_id": "uuid-here",
  "continuation": {"stream_id": 9, "response_ids": [7]}  // null while more waits
}
```

A `tool_question_request` packet opens a question card. The card shows one
question at a time, and Back and Next move between the questions. For each
question, the user picks one option or picks "Other" and types an answer in
place of an option. Submit replaces
Next on the last question, and it is enabled when each question has an answer.
A message that the user types while a question waits goes to the answers
route, not to `send-chat-message`. It answers every question of the response
that waits, and the question's card shows the text. A `tool_question_resolved` packet
shows how the question ended: answered on the card, answered in the chat, or
cancelled. A 409 `APPROVAL_PENDING` means that an approval request of the
response still waits; the draft stays.

## Deployment

### Self-Hosted Deployment

1. **Create `.env` file:**

   ```bash
   VITE_WIDGET_BACKEND_URL=https://your-backend.com
   VITE_WIDGET_API_KEY=your_api_key
   ```

2. **Build with config baked in:**

   ```bash
   bun run build:self-hosted
   ```

3. **Deploy `dist/onyx-widget.js` to your server**

4. **Customer embed:**
   ```html
   <script type="module" src="https://your-cdn.com/onyx-widget.js"></script>
   <onyx-chat-widget
     agent-id="1"
     agent-name="Support"
     logo="https://path-to-your-logo.com/"
   >
   </onyx-chat-widget>
   ```

## Customization

### Styling

The widget uses CSS custom properties (CSS variables) for theming. All styles are scoped within Shadow DOM to prevent conflicts.

**Default Colors (aligned with web/src/app/css/colors.css):**

```css
--theme-primary-05: #1c1c1c; /* Buttons, accents (onyx-ink-95) */
--theme-primary-06: #000000; /* Hover state (onyx-ink-100) */
--background-neutral-00: #ffffff; /* Widget background (grey-00) */
--background-neutral-03: #e6e6e6; /* Background hover (grey-10) */
--text-04: #000000bf; /* Text (alpha-grey-100-75) */
--text-light-05: #ffffff; /* White text on dark (grey-00) */
--border-01: #00000033; /* Borders (alpha-grey-100-20) */
```

**Override via attributes:**

```html
<onyx-chat-widget
  primary-color="#FF6B35"
  background-color="#FFFFFF"
  text-color="#1A1A1A"
>
</onyx-chat-widget>
```

## Browser Support

- ✅ Chrome/Edge 90+ (Chromium)
- ✅ Firefox 90+
- ✅ Safari 15+
- ✅ Mobile Safari (iOS 15+)
- ✅ Mobile Chrome (Android)

**Requirements:**

- ES Modules support
- Custom Elements v1
- Shadow DOM v1
- Fetch API with SSE

## Performance

- **Bundle Size**: ~100-150kb gzipped
- **Initial Load**: Shadow DOM renders immediately
- **Message Latency**: Real-time SSE streaming (<100ms first token)
- **Session Persistence**: sessionStorage (auto-save on each message)
