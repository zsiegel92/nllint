# NLLint for VS Code

The extension starts one `nllint watch --stream` process per configured project in a trusted workspace. While a run is active, the status bar shows how many files and rule checks remain. Each check applies one rule to one file. Hover over the status to see the client and gateway queue counts. Findings appear in native editor diagnostics and the Problems panel. Diagnostic codes link to the Markdown rules. The extension supports multi-root workspaces and restarts failed watch processes with backoff.

## Install

From the NLLint checkout run:

```sh
make cli-install
make ide-install
```

`make ide-install` checks and builds the code, packages `nllint-vscode.vsix`, and force-reinstalls it using `code`. Run **Developer: Reload Window** in VS Code if the updated extension is already loaded. Set `CODE_BIN` for another compatible VS Code CLI. For SSH or a dev container, install and configure NLLint where the workspace extension host runs.

## Configure

The extension discovers `.nllintrc.jsonc` files in the workspace. When it finds none in a folder, it asks the CLI to find the settings for that project, including a matching global `settings.jsonc`. It contributes the project JSON Schema for `.nllintrc.jsonc` files.

Set `NLLINT_GATEWAY_BASE_URL` and `NLLINT_GATEWAY_API_KEY` on the extension host or store them in `~/.config/nllint/config.json`. Use the keys `gateway_base_url` and `gateway_api_key` in that JSON file. The binary defaults to `nllint` on `PATH` and can fall back to `~/.local/bin/nllint`. Set `nllint.executablePath` to override it.

Run **NLLint: Restart Watchers** after adding external settings or changing credentials. Use **NLLint: Show Output** for check progress, errors, and precondition output. Longer checks show how many files are waiting locally, being prepared or sent, pending on the gateway, and included in the current bulk poll. Checks that submit files also show a completion summary. Set `nllint.trace.server` to `messages` or `verbose` to inspect the watch protocol.

For development, run `pnpm install --frozen-lockfile`, `pnpm check`, and `pnpm build` in this directory.

## Annotate a diagnostic

On a saved file, open **Quick Fix** for an NLLint diagnostic and choose **NLLint: Confirm violation** or **NLLint: Mark as no violation**. The gateway verifies the file version and records the key owner as the human labeler with IDE attribution. The extension hides rejected ranges immediately and restores them if the write fails. After a successful write it asks the watcher to refresh the file. Annotations made in the browser or by remote clients arrive on the periodic gateway sync. Install the matching CLI and extension versions for immediate refresh.
