---
name: artifact
description: "Use this skill when the user wants an artifact, a published artifact, or a web page that they keep and open again: a dashboard, a report page, a tracker, a calculator or another small app. It also applies when they say 'publish this as an artifact', site, web app, landing page or 'something I can open by a link'. It covers how to write one HTML file that Onyx publishes as an artifact, how to publish and update it, how the page keeps saved data and reads live data of a connected app, and what a published artifact cannot do. Do not use it for a chart or diagram inside the answer (use show_widget), or for an HTML file that the user only wants to download."
---

# Published artifacts

A published artifact is one HTML file that you publish from this chat as a file and then publish as an artifact. A published artifact runs with its scripts in the file's tab of this chat, and in its own window at a link that stays the same and ends in `/artifacts/<id>`. Both show the newest version of the file. When you talk to the user, call it an artifact. In this skill, "the page" is the artifact's HTML document.

A published artifact runs in the same sandboxed frame as a `show_widget` visual, with the same design system. A page written for that frame looks like part of Onyx in light and dark mode, with no styling work from you.

> **Path convention**: Run all commands from your working directory, the chat session folder. The skill files are read-only at `${CLAUDE_SKILL_DIR}/`. Never `cd` into the skill directory.

## Steps

1. **Read the design guide.** Call the visuals guide tool, which is named `read_me` or `read_widget_guide`, with the `modules` that the page uses: `chart` for charts, stat tiles and dashboards, `interactive` for filters, calculators and other controls, `data_viz` for custom data visuals with D3. Add `mockup` only for a page that imitates an application screen. The whole guide applies to a page, except the rows of [A page is not a visual](#a-page-is-not-a-visual). In a chat that has no such tool, keep to the classes and patterns of `template.html`.
2. **Get the content.** For real data, read the files, run the searches and call the tools first, then put the values in the page: a published artifact cannot load anything from the web when it runs. For made-up data, write one data block and derive every number, chart and table from it, so they agree under every filter. A tool with no data, such as a calculator, skips this step. What changes after you publish, such as entries that people make in the page, goes in the page's [saved data](#saved-data). Data that the page must read new from a connected app each time it opens comes through a [data request](#data-requests).
3. **Write the file.** Copy `${CLAUDE_SKILL_DIR}/template.html` to `<name>.html` in the working directory and change it. The name is lowercase with hyphens, such as `pipeline-review.html`.
4. **Check it.** Run `node ${CLAUDE_SKILL_DIR}/scripts/check_page.js <name>.html`. Fix every error. Fix every warning too, unless it is a false alarm. The checker reads the file and does not run it, so read your script once more for a crash on empty or missing data.
5. **Publish the file**, with a `title` in sentence case, such as "Pipeline review". The title is the page's name in Onyx.
6. **Publish the artifact**, for the first version only: publish the published file as an artifact, with the `library_file_id` from the publish result. That returns the artifact's link.
7. **Tell the user**, in two or three sentences: what the artifact shows, that it runs in the file's tab of this chat and at its link, which you give, and the limits that matter for this page: a data page is a snapshot that you can refresh on request, made-up values are illustrative, and whether the page saves what people enter. Do not paste the page's code into the reply. When you could not publish the artifact, say in place of the link that the user selects **Open as published artifact** on the file.

To change an artifact, edit the same file and publish the same path again. That adds a version, which you do not publish as an artifact again, and the user's link shows it after a reload. A new file name makes a new artifact with a new link, so keep the name.

When the request leaves out something that the page must show, such as a currency or a date range, pick the common default and state it in the header line.

## In a run of an automation

An automation can name one published artifact, and each of its runs refreshes that artifact with nobody watching. The run's first message names the artifact and its library file. Such a run starts in a new chat, so the artifact's file is not in the working directory.

When the page shows its data from its [saved data](#saved-data), get the new data, read the value, and write the new data with the revision that the read gave. That is the whole refresh: publish no version. Else publish a new version:

1. Copy the newest version of the artifact into the working directory, with the operation that copies a published artifact. The copy is at `pages/<page id>/<file name>`.
2. Get the new data, then change the data block and the date in the header line. Keep the layout and the file name.
3. Run the checker, as in step 4 above.
4. Publish the file as the artifact's new version, with the operation that publishes the automation's artifact. Give it the version that you copied as the expected current version.

Do not publish the file as a new file: the automation's artifact stays as it was. Such a run cannot publish a file as a new artifact. It cannot add a version to another published artifact, or read or write the saved data of another one. No run of an automation can change an artifact's data requests: a new version keeps the list that the artifact has, and only the user changes the list, in a chat that is not a run's. The run is a success only when it writes its artifact's saved data or publishes a new version of its artifact. When you cannot get the new data, write and publish nothing and say why.

## An artifact of another user

A user who is an editor of another user's artifact can ask you to change it. The artifact's file is not among the user's own files, so the operations on those files do not reach it.

1. Copy the artifact into the working directory, with the operation that copies a published artifact. Give it the artifact's id, which is the last part of the artifact's link. The copy has the artifact's own file name, in a folder for that artifact: `pages/<page id>/<file name>`. Two artifacts with one file name get two folders.
2. Make the change in that copy, in place. Keep the layout and the file name. Do not copy the artifact again before you publish: a second copy of the same artifact replaces the first, with your change.
3. Run the checker, as in step 4 above.
4. Publish the file with the operation that publishes a version of a published artifact. Give it the artifact's id and the version that you copied as the expected current version.

To change the artifact's data requests, give the whole new list as `data_requests` with that publish. The user approves the list on a card. Onyx asks each other person who opens the artifact to allow the new list, and tells the owner of the change when the user is an editor.

Everyone who opens the artifact sees the new version at once. Do not publish the file as a new file and do not publish it as an artifact: that makes a new artifact of the user's own, and the shared artifact stays as it was.

## A page is not a visual

| | Visual (`show_widget`) | Published artifact |
|---|---|---|
| Code | An HTML fragment, at most 64 KB | A whole HTML file, at most 5 MiB |
| Document | Onyx supplies all of it | Onyx still supplies the head: the charset, the viewport, the fonts and the theme. From your `<head>`, only `<style>` and `<script>` elements have an effect |
| Text | The reply explains the visual, which holds no prose | The page explains itself: a title, a line with its scope and date, section headings, and short notes where a reader needs them |
| Title | A snake_case ID | A sentence case title on publish, and a lowercase file name with hyphens |
| Width | The chat column, 340 to 760px | The whole window, from a 360px phone to a wide desktop. The guide's advice for a narrow column, and its expanded view, do not apply |
| Look | Outlined cards, and a legend under the chart | The page look of [Page layout](#page-layout): filled cards, a display face for the title and the key numbers, and a legend above the chart. The guide's sizes for `card`, `tile`, `stat`, `label` and `chart` are other sizes in a page |
| Height | At most 1600px | Any height. The page scrolls |
| Streaming | Draws in as you write it | Loads complete, so a script may fill in values and build table rows, in place of the guide's rule that every row and value is in the markup. Labels, headings and controls stay in the markup. A script changes a label's text only when a control changes what its value means |
| `sendPrompt` | Sends a message to the chat | Does nothing. A page cannot talk to the chat. Leave out every `sendPrompt` call and "ask the chat" button that the guide's examples show, and the message length rules |
| Theme switch | Updates in place | The page loads again in the new theme, so it needs no `onyx.onThemeChange` |
| Data | Shown once, in the answer | A snapshot that people open later. See [Data that ages](#data-that-ages). A page can also keep [saved data](#saved-data), which a visual cannot |

Everything else is the same: the guide's helper classes, the theme variables, the Tabler icons, `onyx.applyChartTheme(Chart)`, the chart and table switch that a card with a chart gets, the number formats and the accessibility rules.

## What a page cannot do

The frame blocks these. The checker finds the ones it can see in the text.

- **No network.** `fetch`, `XMLHttpRequest`, `WebSocket` and `EventSource` fail. Put the data in the file, as JSON in a `<script type="application/json">` element. Live data of a connected app comes only through a [data request](#data-requests).
- **No external files.** Stylesheets, fonts, images and scripts from other addresses do not load, and an `<iframe>` cannot load an address. Use the Onyx classes in place of Tailwind or Bootstrap, the Tabler icons in place of other icon sets, and inline SVG or `data:` URLs for images. Onyx serves three libraries for a page: `/widget-libs/chart.js`, `/widget-libs/chartjs-adapter-date-fns.js` and `/widget-libs/d3.js`. Load them with the exact tags that the guide gives.
- **No browser storage.** `localStorage`, `sessionStorage`, `indexedDB` and cookies throw an error, and the page has no address of its own, so `location.hash` and `history` do not keep state either. State in script variables starts over on a reload and on a theme switch. To keep something, use the page's [saved data](#saved-data). A page that takes typed entries, such as amounts or names, and does not save them says so near the fields: "Your entries are not saved." A filter or a slider needs no such line.
- **No dialogs, navigation or forms.** `alert`, `confirm` and `prompt` show nothing, and `window.open` opens nothing. A page that navigates (`location.href = …`, `location.reload()`) stops, and the user must reload it. A form does not submit, and its `submit` event never fires. Show messages in the page, and run each action from a click handler on a `<button type="button">`, as the guide says.
- **Links ask first.** A link to a web address opens after the user confirms it.
- **One file.** No second page, no imports.

## Saved data

A published artifact has its own store of named JSON values in Onyx. Everyone who opens the artifact reads the same values, and a new version of the page keeps them. Use it for what changes after you publish: entries that people make in the page, such as tasks, votes or notes, and data that you refresh without a new version.

The page's script uses `onyx.data`. Each call returns a promise.

| Call | Resolves to |
|---|---|
| `onyx.data.get(name)` | `{ value, revision, updatedAt }`, or `null` for a name that has no value |
| `onyx.data.set(name, value, revision)` | `{ revision, updatedAt }` of the value as saved |
| `onyx.data.delete(name, revision)` | `null`, when the value is gone |
| `onyx.data.list()` | `[{ name, revision, size, updatedAt }]`, every name without its value |

- **A write names a revision.** Each saved value has a `revision`. `set` and `delete` take the revision that the page read, and `set` takes `null` for a name that has no value. When someone changed the value after the page read it, Onyx refuses the write: the promise rejects with an error whose `code` is `conflict` and whose `current` is the value as it is now, or `null` when the name has none. Make the person's change again on `current.value`, and write with `current.revision`. Never write over a value that the page did not read.
- **One write for each click or key press.** `set` and `delete` work only within five seconds after the person clicks or presses a key in the page, and each such action allows one write. After a `conflict`, the same action allows one more write: write again at once. Any other write rejects with `no_user_action`: one when the page loads, a second one for the same action, or one that comes later. So write in the action's handler, and keep what one action changes in one value. The handler can read the value first and then write it, but it cannot wait for the person or for a timer. A drag that lasts longer than five seconds cannot save when it ends, so move things with buttons. A read needs no action.
- **Not everyone can write.** Only a person who can edit the page writes. For anyone else, a write rejects with `read_only`: the page still shows the data, and says that this person cannot change it.
- **Names and sizes.** A name has 1 to 128 characters: letters, digits and `. _ : -` after a first letter or digit. A value is any JSON, with at most 5 MiB and 64 levels of lists and objects. A page has at most 1000 names and 100 MiB of saved data. Use a few names, such as `tasks` and `settings`, and not one name for each row.
- **Errors.** A call rejects with an `Error` that has a `code` and a `message`. The codes are `conflict`, `no_user_action`, `read_only`, `too_large`, `invalid`, `too_many` and `unavailable`. `too_many` means that more than 100 calls of the page wait for an answer. Show a failure in the page, near what the person did.
- **Loading.** The first read takes a moment. Show the page's layout with a loading line until it ends, and an empty state when the name has no value.
- **Fresh data.** The page has what it read. To show what another person, or you in the chat, saved after that, read again when the person acts, or on a timer of 30 seconds or more.
- **Order.** Onyx runs a page's requests one at a time, in the order that the page makes them.

This list saves each new task, and makes the change again when someone else saved first:

```html
<section class="card">
  <h3>Tasks</h3>
  <ul id="tasks"></ul>
  <div class="label" id="tasks-status" role="status">Loading the tasks.</div>
  <label for="task-text">New task</label>
  <input id="task-text">
  <button type="button" class="primary" id="task-add">Add</button>
</section>
<script>
  const taskList = document.getElementById("tasks");
  const taskStatus = document.getElementById("tasks-status");
  const taskText = document.getElementById("task-text");
  let tasks = null;

  function showTasks(entry) {
    tasks = entry;
    const texts = entry ? entry.value : [];
    taskList.replaceChildren(
      ...texts.map((text) => {
        const item = document.createElement("li");
        item.textContent = text;
        return item;
      })
    );
    taskStatus.textContent = texts.length ? "" : "No tasks yet.";
  }

  async function saveTasks(change) {
    for (;;) {
      const next = change(tasks ? tasks.value : []);
      try {
        const saved = await onyx.data.set("tasks", next, tasks ? tasks.revision : null);
        showTasks({ value: next, revision: saved.revision });
        return;
      } catch (error) {
        if (error.code !== "conflict") {
          taskStatus.textContent =
            error.code === "read_only"
              ? "You can read this list, but you cannot change it."
              : "The task was not saved. Try again.";
          return;
        }
        showTasks(error.current);
      }
    }
  }

  document.getElementById("task-add").addEventListener("click", () => {
    const text = taskText.value.trim();
    if (!text) return;
    taskText.value = "";
    saveTasks((list) => [...list, text]);
  });

  onyx.data.get("tasks").then(showTasks, () => {
    taskStatus.textContent = "The tasks did not load. Reload the page.";
  });
</script>
```

You can read and write an artifact's saved data from the chat too, with the artifact's `library_file_id`: read a value, or list the names, and write a value. Do that to put the first data into a new artifact, and to refresh data on request or in a scheduled task. Your write follows the same revision rule, so read the value before you write it. It needs no click. One write from you carries at most 256 KiB, so save larger data under several names.

## Data that ages

- The header line gives the date of the data: "Open deals as of Nov 28, 2026". Keep that date in the data block, as the template does. Made-up data gets a date too.
- Compute ages and "days open" from that date, and not from `new Date()`. The counts stay as they were on that date, so the ages must too.
- When the values are estimates or made up, the header line says so: "Illustrative values".
- A value that the page reads through a data request is live. Give its time from the read's `fetchedAt`, not from the data block.
- A page does not refresh by itself. To refresh it, the user asks you, and you publish a new version of the same file. An automation that names the artifact does the same on a schedule. For data that you refresh often, keep the data and its date in the page's saved data: the page reads them when it opens, and you write new values with no new version.

## Data requests

A data request is one read action of an app that the user connected, with fixed arguments. Onyx runs it on the own login of each person who opens the artifact, so two people can see different data. Onyx asks each person to allow the artifact's requests before the first one runs, and to sign in to an app that needs it. A person who has no access to the app, who does not sign in or who does not allow the requests gets the page without that data.

Declare an artifact's data requests when you publish the file as an artifact, in the `data_requests` list of that operation:

- Each request has a `name` in lowercase letters, digits and `_`, such as `open_issues`. Its `integration` is the app's id in the form `integration:<number>`. Its `action` is the name of one read action of that app. Its `arguments` are the arguments that every run sends.
- A page can have at most 20 data requests. The arguments of one request can have at most 16 KB and 64 levels of lists and objects.
- Only a read action can be a data request, and only while no rule of an admin or of the user blocks the action or asks for approval. The call says why a request cannot be in the list.
- The user approves each new list on a card, and the call waits for the answer. The page gets no request that the user did not approve.
- The list is the whole list. To change it, publish the same file as an artifact again with the new list. An empty list removes every request. A call with no list keeps the list.
- A new version of the file keeps the list, so you do not publish the file as an artifact again for it.

Declare a request only for a page whose code reads it. Before you declare a request, call the same action with the same arguments in the chat, so that you know the shape of its result, and write the page for that shape.

The page's script reads a request with `onyx.request(name)`, which returns a promise.

- **The result.** The promise resolves to `{ result, fetchedAt }`. `result` is the output of the action as JSON. `fetchedAt` is the time of the call, as an ISO 8601 string.
- **The page sends the name only.** It cannot change the action or the arguments. A page that needs the same action with other arguments declares one more request.
- **No click is needed.** Read the request when the page loads.
- **Results are kept for 15 minutes.** A person who opens the page again in that time gets the same result, and a second read in that time makes no new call. So show the time of the data from `fetchedAt`, and do not read a request again on a timer shorter than 15 minutes.
- **Size.** A result can have at most 1 MiB. Choose arguments that keep the result small, such as a limit or a filter.
- **Errors.** The promise rejects with an `Error` that has a `code` and a `message`. The `message` is a sentence for the person, in their language: show it where the data would be, and keep the rest of the page. The codes are `stopped`, `failed`, `too_large`, `busy`, `too_many`, `unknown_request`, `stale_version`, `unavailable` and `invalid`. `busy` means that the data is still loading after about a minute. `too_many` means that more than 100 calls of the page wait for an answer. A stopped request is one that Onyx does not run for this person, for example because the person did not sign in to the app, did not allow the requests, or a rule blocks the action. Its error also has a `cause`. So give each part of the page that reads a request its own message that names the app it needs, and keep the rest of the page. After `stale_version`, the page at its link loads its newest version by itself. In the file panel of a chat it does not, and the `message` tells the person to reload.
- **Loading.** A read can take up to a minute. The first read also waits while the person answers Onyx's question, and so does a saved data call after it. Show the page's layout with a loading line until it ends.
- **Order.** A read of a request waits its turn with the page's saved data calls.

This card reads the request `open_issues` and shows its list, or the reason why it has none:

```html
<section class="card">
  <h3>Open issues</h3>
  <div class="label" id="issues-status" role="status">Loading the issues.</div>
  <ul id="issues"></ul>
</section>
<script>
  const issueList = document.getElementById("issues");
  const issueStatus = document.getElementById("issues-status");

  onyx.request("open_issues").then(
    ({ result, fetchedAt }) => {
      const issues = Array.isArray(result) ? result : [];
      issueList.replaceChildren(
        ...issues.map((issue) => {
          const item = document.createElement("li");
          item.textContent = String(issue.title);
          return item;
        })
      );
      issueStatus.textContent = issues.length
        ? "As of " + new Date(fetchedAt).toLocaleString()
        : "No open issues.";
    },
    (error) => {
      issueStatus.textContent = error.message;
    }
  );
</script>
```

## Page layout

`template.html` is a complete dashboard in the page look. Start from it. A page's frame gives these, in light and dark mode:

| Write | For |
|---|---|
| `<main class="page">` | The container: the whole window, with 24px at its sides. Give it no `max-width` |
| An `h1`, then a `p` | The title in the display face, and one line with the scope and the date of the data. The key values of the line go in `<b>` |
| `role="tablist"`, `role="tab"`, `role="tabpanel"` | Tabs, for a page with several views. The frame shows the selected tab's panel and moves between tabs with the arrow keys, so write no script for them |
| `grid`, `grid start` | A row of up to four tiles or cards, 16px apart, that wraps down to one on a phone. The cards of a row have one height. With `start`, each card keeps its own height: use it for a row of cards with text or lists |
| `tile` | A key number: a `label`, a `stat` and a `label` line under it. The unit goes after the value, in a `<small>`. A value that is off target takes `style="color: var(--color-caution)"` |
| `card` | A chart, a table, a list or a text, under an `h3` and a `label` line. A `<footer>` in it is a muted last line under a rule |
| `display` | A larger line in the display face, such as the name of the next item. The font is `var(--font-display)` |
| `pill`, `pill dashed`, `pill quiet` | A small outline label before a text: for what is fixed, what is planned, and what is missing |
| `list` | A `ul` of rows under hairlines. Each `li` has a muted first element, such as a date, and a second element with one `div` for each line |
| `note` | A muted, indented block of small lines, under a table or a text |
| `num` | On a `th` or `td`: a right-aligned column of numbers. A `<small>` in a cell is a muted second line, and a `td` with `label` is a muted row number |
| `legend` | A chart's legend, between the `label` line and the `chart` area: one `<span><i class="swatch tone-1"></i>Name</span>` for each entry. `swatch dashed` is the key of a dashed line |

```html
<div role="tablist" aria-label="Views">
  <button type="button" role="tab" id="tab-overview" aria-controls="overview" aria-selected="true">Overview</button>
  <button type="button" role="tab" id="tab-orders" aria-controls="orders">Orders</button>
</div>
<section role="tabpanel" id="overview" aria-labelledby="tab-overview">
  <div class="grid">
    <div class="tile"><span class="label">Sales, 7-day average</span><span class="stat" style="color: var(--color-caution)">$512<small>per day</small></span><span class="label">Target $600</span></div>
  </div>
</section>
<section role="tabpanel" id="orders" aria-labelledby="tab-orders" hidden>
  <div class="card">
    <h3>Next order</h3>
    <div><span class="pill dashed">Tomorrow · 9:00 AM</span></div>
    <p class="display">Fiction restock</p>
    <footer>Then Friday: the children's shelf</footer>
  </div>
</section>
```

- **Header.** The `h1` names the page's subject. Page-wide filters sit at the end of the header row.
- **A dashboard or report.** Key numbers come first, as a `grid` of `tile`, then charts, then tables, each in a `card` in a `grid`. A control that changes the numbers, such as a what-if slider, gets its own `card` under the header. Each tab's panel holds its own rows.
- **A tool** (a calculator, a converter, a planner). The controls come first, in their own section under the header, and the results sit right under them, as the `interactive` module says. Each field has a visible label, above it or at its start, and room for an error line under it.
- **Charts.** A `chart` area is 190px tall in a page. Write the legend in markup and turn off the chart's own with `plugins: { legend: { display: false } }`. Bars that a rule colors take an array of colors, and the `label` line states the rule. A series that only gives context, such as a plan beside the actual values, takes `var(--series-quiet)`. A target is a dashed line dataset with an `endLabel`, as the guide says. A chart beside a long table stretches, so put those in two rows.
- **Narrow screens.** You cannot preview the page, so rely on rules that wrap. Give a table at most four columns at 360px: hide the others under 560px with a media query, as the template does.
- **Background.** Leave `html` and `body` alone. Onyx supplies the background, the fonts and the text color.
- **Your CSS.** The page look needs none. A rule styles your own class names: `.page-head`, `.deal-table`. A rule that ends in a base element or an Onyx class, such as `table`, `.page table` or `.card`, changes the Onyx look of that element, so give the element a class of your own. Spacing follows the guide's scale: 4, 8, 12, 16, 24 and 32px.
- **Units.** Each chart's `label` line states its unit, as the guide says, because the chart's table view shows plain numbers. A table column states its unit in its heading or in each value. A currency amount keeps its symbol.
- **Controls.** Every filter and field has a visible label, and the first view already shows a result. One `render()` function updates every number, chart and table from the state, and each chart's `aria-label` with its key values. Controls call it on `input`. A slider or a text field is at most 560px wide.
- **Invalid and empty states.** For invalid input, show the message by the field, keep the last valid result and dim it. A filter that matches nothing hides the table and shows a sentence.
- **No comments** in the code, as in a visual.

## Checklist before you publish

1. The checker prints no errors, and no warning that you can fix.
2. All data is in the file, in the page's saved data, or read through a declared data request. Every number on the page is rounded, and its unit is stated.
3. Every color is a theme variable, a tone class or `light-dark()`.
4. Every number, chart and table changes with every filter, or its label says which scope it keeps.
5. The header says what the page shows and, for data, its date.
6. A page that takes entries saves them in its saved data, or says that they are not saved.
7. Each write of saved data runs in a click or key handler, within five seconds of the press, names the revision that the page read, and makes the change again after a `conflict`.
8. Each read of a data request shows a loading line, then the data with its time, or the error's `message`.
9. The file name is the same as the earlier version's, when this is a change to a page.
