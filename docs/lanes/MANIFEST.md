# Lane manifest (`lanes/<id>.lane.json`)

Every community lane has a manifest next to its module. It says what the
lane is, what it touches, and how it behaves when the board is locked. The
reviewer reads it first, and `scripts/check-lane.py` checks it against the
schema in [`lane-manifest.schema.json`](lane-manifest.schema.json) and
against what the code really does.

The board itself does not read the manifest. Installing still goes through
`lanes/manifest.py`. The manifest is the lane's statement for review: a
lane whose code does more than its manifest says fails the check.

## Example

```json
{
  "schema": 1,
  "id": "countdown",
  "title": "COUNTDOWN",
  "version": "0.1.0",
  "author": "argus-maintainers",
  "license": "MIT",
  "description": "Days left until the dates you list in config.json lane_settings.",
  "min_argus": "0.1.4",
  "js_prefix": "cd",
  "permissions": ["commands"],
  "endpoints": [],
  "shows_when_locked": false,
  "settings": {
    "events": {"type": "array", "description": "[{\"name\": \"Trip\", \"date\": \"YYYY-MM-DD\"}]", "default": []},
    "keep_past_days": {"type": "number", "description": "Days a passed date stays visible.", "default": 7}
  }
}
```

## Fields

| Field | Required | Rule | Meaning |
|---|---|---|---|
| `schema` | yes | `1` | manifest format version |
| `id` | yes | `^[a-z][a-z0-9]{1,15}$` | lane id. Equals `LANE_ID`, the file names, and the root element `#l<id>` |
| `title` | yes | 1–24 chars | tile header. Equals `TITLE` |
| `version` | yes | semver | the lane's own version. Bump it when you change the lane |
| `author` | yes | 1–60 chars | your GitHub handle (no real name or email needed) |
| `license` | yes | `"MIT"` | lanes ship inside Argus, which is MIT |
| `description` | yes | 10–200 chars | one line, shown to reviewers and users |
| `min_argus` | no | `x.y.z` | oldest Argus the lane works on |
| `js_prefix` | yes | `^[a-z][a-z0-9]{1,7}$` | every JS global starts with it (`cdMount`, `CD`). Must not clash with another lane |
| `permissions` | yes | list, see below | what the Python does besides computing |
| `endpoints` | no | host names | every internet host the lane calls. Needs `network`. Never LAN hosts |
| `shows_when_locked` | yes | bool | `false`: `collect()` returns an empty locked payload while locked |
| `settings` | no | `{key: {type, description, default}}` | keys read from `config.json` → `lane_settings.<id>` |
| `homepage` | no | `https://...` | where the lane is discussed or documented |

Unknown fields are an error, so a typo can't hide.

## Permissions

| Permission | Declare it when the Python... | The checker looks for |
|---|---|---|
| `network` | talks to the internet | `socket`, `ssl`, `urllib`, `http`, `ftplib`, `smtplib` imports |
| `ssh` | runs commands on the user's machines | `paramiko` |
| `subprocess` | starts local programs | `subprocess` |
| `files_read` | reads files or lists folders | `open(...)`, `.read_text()`, `os.listdir`, `glob` |
| `files_write` | writes, moves or deletes files | `open(..., "w")`, `.write_text()`, `os.remove`, `shutil` |
| `commands` | has buttons (`def command`) | `def command` |

Used but not declared fails the check. Declared but not used is a warning.
Permissions are labels for the reviewer, not a sandbox. See [TRUST.md](TRUST.md).

## `shows_when_locked`

Pick `false` unless the tile shows nothing personal. Clock and weather are
fine. Dates, names, files, prices and holdings are not. With `false`, the
checker requires `collect()` to call `unlocked()` and the tile to render a
locked state. With `true`, the reviewer has to agree the data is harmless
on a locked screen.

## Settings

```json
"settings": {
  "city": {"type": "string", "description": "Shown in the tile header.", "default": ""}
}
```

`type` is one of `string`, `number`, `boolean`, `array` or `object`. The
user puts the values in `%APPDATA%\Argus\config.json`:

```json
"lane_settings": {"weather": {"city": "Utrecht"}}
```
