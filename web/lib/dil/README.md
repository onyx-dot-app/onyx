# DIL

DIL is the language of interactive answer cards. A model writes a card in a
fenced `dil` block. This package reads the card and returns a tree of views. It
does not render anything: its caller draws the views.

The package imports nothing from Onyx. Its only dependencies are `acorn` and
QuickJS, which `web/package.json` installs.

## Modules

Import each module by its path, for example
`import { createDilParser } from "@onyx-ai/dil/dilParser"`. There is no barrel:
the sandbox loads QuickJS, and only the compute modules may import it.

| Module                 | What it does                                                                   |
| ---------------------- | ------------------------------------------------------------------------------ |
| `dilParser`            | Reads card source into a syntax tree. Accepts a partial source while it streams |
| `dilRuntime`           | Evaluates a syntax tree with control values into views and chart data          |
| `expressions`          | A bounded evaluator for the JavaScript subset that cards can use               |
| `drawing`              | Checks SVG elements and attributes, and builds safe SVG properties             |
| `events`               | Reads click, hover, drag and change handlers into state changes                |
| `analysis`             | Chart layout (stacks, waterfalls, ticks) and CSV export                        |
| `validation`           | Detects a dollar chart that is off by 1,000 or 1,000,000 against the question  |
| `limits`               | The budgets for what a model writes                                            |
| `sandbox`              | Runs `<compute>` blocks in QuickJS with time, memory and output limits         |
| `compute`              | Runs a card's compute job in one sandbox and keeps its first suspect verdict   |
| `compute.worker`       | The Web Worker that runs `compute`                                             |
| `computeQueue`         | The rules of both clients: job order, queue limit, and aborted jobs            |
| `computeClient`        | Runs compute jobs in one shared worker, and recovers from a stalled one        |
| `inlineComputeClient`  | `computeClient` for a page without workers: runs jobs on the page, in order    |
| `createComputeWorker`  | Starts the worker. Tests replace it                                            |

## Safety

- Expressions run in `expressions.ts`, never with `eval`. Each card has an
  evaluation budget, arrays hold at most 240 items, and strings at most 2,048
  characters.
- `<compute>` code runs only in QuickJS: in a worker, or on a page that
  cannot start one. The guest has no host
  bindings, each run starts from an empty context, and a run stops after
  150 ms.
- Drawings accept only known shapes and attributes. Event, `style`, `href` and
  `src` attributes fail the card.

## Tests

```sh
cd web
bun run test:dil
```

The suite runs with coverage. CI fails when the package, or one file, drops
below the floors in `jest.config.cjs`. Raise the floors after you add tests.
`web`'s main Jest run skips this package.
