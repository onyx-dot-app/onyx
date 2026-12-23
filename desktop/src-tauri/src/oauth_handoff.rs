//! Brings an integration's OAuth sign-in back from the system browser.
//!
//! The web app marks a sign-in that the desktop app started with a `.desktop`
//! state suffix. The callback page in the browser then opens
//! `onyx://oauth-callback?origin=..&path=..`, and the app completes the
//! callback on its own server, where the main window has the session.

use std::collections::VecDeque;
use std::sync::{Mutex, MutexGuard};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use tauri::{AppHandle, Manager};
use tauri_plugin_deep_link::DeepLinkExt;
use url::Url;

use crate::main_window;
use crate::state::AppState;

const HOST: &str = "oauth-callback";
const STATE_SUFFIX: &str = ".desktop";
/// How long the waiting page has to take the callback.
const CLAIM_TIMEOUT: Duration = Duration::from_secs(2);
/// How much longer the app waits for the answer of a page that took it.
const ANSWER_TIME: Duration = Duration::from_secs(1);
/// The longest usual time from a link to its page: the claim, then the
/// session check and renewal in `windows::route_to`.
const DELIVERY_TIME: Duration = Duration::from_secs(15);
const REMEMBERED_CALLBACKS: usize = 32;

/// The callback pages of the web app; the same list as
/// `web/src/lib/oauth/desktopCallback.ts`.
fn is_callback_path(path: &str) -> bool {
    let is_slug = |segment: &str| {
        !segment.is_empty()
            && segment
                .chars()
                .all(|c| c.is_ascii_alphanumeric() || c == '-' || c == '_')
    };
    let segments: Vec<&str> = path.split('/').collect();
    match segments.as_slice() {
        ["", "mcp" | "federated", "oauth", "callback"] | ["", "oauth-config", "callback"] => true,
        ["", "admin", "connectors", source, "oauth" | "auth", "callback"]
        | ["", "connector", "oauth", "callback", source] => is_slug(source),
        _ => false,
    }
}

/// The callback on the server that `link` names, without the state suffix.
/// `None` if the link is not a callback that a desktop app on `server` started.
fn callback_url(server: &Url, link: &Url) -> Option<Url> {
    let param = |name: &str| {
        link.query_pairs()
            .find(|(key, _)| key == name)
            .map(|(_, value)| value.into_owned())
    };
    // The code belongs to the server that started the sign-in.
    if param("origin")? != server.origin().ascii_serialization() {
        return None;
    }
    let mut url = main_window::server_url_join(server, &param("path")?).ok()?;
    if !is_callback_path(url.path()) {
        return None;
    }
    let mut marked = false;
    let pairs: Vec<(String, String)> = url
        .query_pairs()
        .map(|(key, value)| match value.strip_suffix(STATE_SUFFIX) {
            Some(state) if key == "state" => {
                marked = true;
                (key.into_owned(), state.to_string())
            }
            _ => (key.into_owned(), value.into_owned()),
        })
        .collect();
    if !marked {
        return None;
    }
    url.query_pairs_mut().clear().extend_pairs(pairs);
    url.set_fragment(None);
    Some(url)
}

/// The callbacks that the app got. The browser page can open the same link
/// again (its button), but the code works only once.
#[derive(Default)]
struct Received(VecDeque<(String, Instant, bool)>);

impl Received {
    /// Whether to deliver `url` now: not if a page got it, or if a delivery
    /// started a moment ago. A delivery that failed can be tried again.
    fn accept(&mut self, url: &Url, now: Instant) -> bool {
        let known = self.0.iter().position(|(known, ..)| known == url.as_str());
        if let Some(index) = known {
            let (_, at, delivered) = &self.0[index];
            if *delivered || now.duration_since(*at) < DELIVERY_TIME {
                return false;
            }
            self.0.remove(index);
        } else if self.0.len() == REMEMBERED_CALLBACKS {
            self.0.pop_front();
        }
        self.0.push_back((url.to_string(), now, false));
        true
    }

    fn delivered(&mut self, url: &Url) {
        for (known, _, delivered) in &mut self.0 {
            *delivered |= known == url.as_str();
        }
    }
}

static RECEIVED: Mutex<Received> = Mutex::new(Received(VecDeque::new()));

fn received() -> MutexGuard<'static, Received> {
    RECEIVED.lock().unwrap_or_else(|p| p.into_inner())
}

/// Called for each page that the main window loads.
pub fn page_loads(url: &Url) {
    received().delivered(url);
}

/// The page may take the callback only before `deadline` (Unix milliseconds):
/// after it, the main window loads the callback.
fn claim_script(url: &Url, deadline: u128) -> String {
    let url = serde_json::Value::from(url.as_str());
    format!(
        "Date.now() < {deadline} && window.__ONYX_DESKTOP__?.claimOAuthCallback?.({url}) === true"
    )
}

/// Whether a launch argument is an integration callback. `handle_callback`
/// then shows the window, so the launch must not also open the home page.
pub fn is_callback_link(arg: &str) -> bool {
    Url::parse(arg).is_ok_and(|link| is_callback(&link))
}

fn is_callback(link: &Url) -> bool {
    link.scheme() == "onyx" && link.host_str() == Some(HOST)
}

fn callback_on_server(app: &AppHandle, link: &Url) -> Option<Url> {
    let server = Url::parse(&app.state::<AppState>().server().ok()?).ok()?;
    callback_url(&server, link)
}

/// The path of the callback that started the app. The deep-link listener is
/// not there yet when that link arrives.
pub fn launch_path(app: &AppHandle) -> Option<String> {
    let links = app.deep_link().get_current().ok()??;
    let link = links.iter().find(|link| is_callback(link))?;
    let url = callback_on_server(app, link)?;
    received()
        .accept(&url, Instant::now())
        .then(|| crate::offline::path_of(&url))
}

/// Handles `onyx://oauth-callback?origin=..&path=..` from the browser.
pub fn handle_callback(app: &AppHandle, link: &Url) {
    if !is_callback(link) {
        return;
    }
    let link = link.clone();
    let app = app.clone();
    // Not in the deep-link listener: a window that is built there deadlocks.
    tauri::async_runtime::spawn(async move {
        let Some(url) = callback_on_server(&app, &link) else {
            log::warn!("ignored an integration sign-in callback that is not for this server");
            crate::windows::show_primary(&app);
            return;
        };
        if !received().accept(&url, Instant::now()) {
            if let Some(window) = app.get_webview_window(main_window::LABEL) {
                crate::windows::bring_forward(&app, &window);
            }
        } else if claimed_by_page(&app, &url).await {
            received().delivered(&url);
        // The user can change the server during the claim.
        } else if callback_on_server(&app, &link).as_ref() == Some(&url) {
            crate::windows::route_to(&app, &crate::offline::path_of(&url));
        }
    });
}

/// Lets the page that started the sign-in complete it in place, so the page
/// keeps its state. False when that page is gone or does not answer; the main
/// window then loads the callback itself.
async fn claimed_by_page(app: &AppHandle, url: &Url) -> bool {
    let Some(window) = app.get_webview_window(main_window::LABEL) else {
        return false;
    };
    // The URL holds the code: only a page of the server gets it.
    if !window.url().is_ok_and(|page| page.origin() == url.origin()) {
        return false;
    }
    let deadline = SystemTime::now() + CLAIM_TIMEOUT;
    let deadline = deadline
        .duration_since(UNIX_EPOCH)
        .map_or(0, |time| time.as_millis());
    let (answer, mut answers) = tokio::sync::mpsc::unbounded_channel();
    let asked = window.eval_with_callback(claim_script(url, deadline), move |result| {
        let _ = answer.send(result.trim() == "true");
    });
    if asked.is_err() {
        return false;
    }
    let claimed = matches!(
        tokio::time::timeout(CLAIM_TIMEOUT + ANSWER_TIME, answers.recv()).await,
        Ok(Some(true))
    );
    if claimed {
        crate::windows::bring_forward(app, &window);
    }
    claimed
}

#[cfg(test)]
mod tests {
    use super::*;

    const SERVER: &str = "https://onyx.example.com";

    fn mapped(origin: &str, path: &str) -> Option<String> {
        let mut link = Url::parse("onyx://oauth-callback").unwrap();
        link.query_pairs_mut()
            .append_pair("origin", origin)
            .append_pair("path", path);
        callback_url(&Url::parse(SERVER).unwrap(), &link).map(|url| url.to_string())
    }

    #[test]
    fn a_callback_loses_the_desktop_state_suffix() {
        assert_eq!(
            mapped(
                SERVER,
                "/mcp/oauth/callback?code=a.desktop&state=s1.desktop"
            )
            .as_deref(),
            Some("https://onyx.example.com/mcp/oauth/callback?code=a.desktop&state=s1")
        );
        for path in [
            "/federated/oauth/callback?code=c&state=s.desktop",
            "/oauth-config/callback?code=c&state=s.desktop",
            "/admin/connectors/google-drive/oauth/callback?code=c&state=s.desktop",
            "/admin/connectors/gmail/auth/callback?code=c&state=s.desktop",
            "/connector/oauth/callback/egnyte?code=c&state=s.desktop",
            "/mcp/oauth/callback?error=access_denied&state=s.desktop",
        ] {
            assert!(mapped(SERVER, path).is_some(), "{path}");
        }
    }

    #[test]
    fn other_links_are_ignored() {
        for path in [
            "//evil.example/mcp/oauth/callback?state=s.desktop",
            "https://evil.example/mcp/oauth/callback?state=s.desktop",
            "/\\evil.example/mcp/oauth/callback?state=s.desktop",
            "mcp/oauth/callback?state=s.desktop",
            "/app?state=s.desktop",
            "/mcp/oauth/callback/../../app?state=s.desktop",
            "/admin/connectors/../oauth/callback?state=s.desktop",
            "/admin/connectors/a.b/oauth/callback?state=s.desktop",
            "/mcp/oauth/callback?code=c&state=plain",
            "/mcp/oauth/callback?code=c",
        ] {
            assert_eq!(mapped(SERVER, path), None, "{path}");
        }
        assert_eq!(
            mapped(
                "https://other.example.com",
                "/mcp/oauth/callback?state=s.desktop"
            ),
            None
        );
    }

    #[test]
    fn only_callback_links_skip_the_normal_launch() {
        assert!(is_callback_link("onyx://oauth-callback?origin=a&path=b"));
        for arg in ["onyx://auth/callback?code=c", "onyx://", "/usr/bin/onyx"] {
            assert!(!is_callback_link(arg), "{arg}");
        }
    }

    #[test]
    fn a_callback_is_delivered_once_but_a_failed_delivery_can_be_retried() {
        let url = Url::parse("https://onyx.example.com/mcp/oauth/callback?code=a&state=s").unwrap();
        let mut received = Received::default();
        let start = Instant::now();
        assert!(received.accept(&url, start));
        assert!(!received.accept(&url, start), "a delivery is running");
        let later = start + DELIVERY_TIME;
        assert!(received.accept(&url, later), "no page got it");
        received.delivered(&url);
        assert!(!received.accept(&url, later + DELIVERY_TIME));
    }

    #[test]
    fn the_claim_script_quotes_the_url() {
        let url = Url::parse("https://onyx.example.com/mcp/oauth/callback?code=a\"b").unwrap();
        assert_eq!(
            claim_script(&url, 5),
            "Date.now() < 5 && window.__ONYX_DESKTOP__?.claimOAuthCallback?.(\"https://onyx.example.com/mcp/oauth/callback?code=a%22b\") === true"
        );
    }
}
