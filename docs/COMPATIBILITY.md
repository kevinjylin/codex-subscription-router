# Compatibility

The patcher is tied to known ChatGPT desktop bundle structures. It verifies
every modified renderer, main-process, and native binary anchor and stops
instead of applying a partial patch. The newest three official builds
are supported.

## Release 0.31.0

| Official ChatGPT version | Bundle build | Codex CLI | `app.asar` SHA-256 |
| --- | --- | --- | --- |
| `26.1103.60933` | `25894` | `0.167.0-alpha.3.2` | `a77588b2dcfa9b394d722dd8c2c8b13d3a09bacd49c839cc715245742dba6048` |
| `26.1106.51428` | `26605` | `0.167.0-alpha.4.1` | `3695c17edcab8d66c1e5f2faa03e07826a59a39bf78b369ec87854547d4843c1` |
| `26.1209.21633` | `38623` | `0.177.0-alpha.2.1` | `4bfbdebd4cddf923266f7458d8b48eb450b59331fd6d5bc1d78dac10cc807a82` |

Build `38623` also requires its separate renderer archive, `webview.asar`, to
have SHA-256 `38b0c25945cf61fbb6e51ba38a70c657ce45889cba1fe9d023a52f0c48cab147`.

Architecture: Apple silicon (`arm64`).

A different official build is rejected by default; `--allow-untested-source`
is a diagnostic override only. Never weaken an anchor, count, or hash check to
make a new build complete. Port it with the `port-chatgpt-build` skill in
`.agents/skills/`.
