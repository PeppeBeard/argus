# Lane trust model

**A lane is code that runs on your PC with your rights.** Its Python runs
inside the board process, with the same access as Argus itself: your files,
your network, your SSH keys and your `config.json`. Its JS runs in the
board window. No sandbox stands between a lane and your machine. Argus
keeps you safe by deciding which lanes reach you, and how.

## The rules

1. **Lanes ship with Argus.** A community lane reaches users only by being
   merged into the Argus repository and arriving in a normal update (the
   same pull-and-build you installed with). There is no lane store, no
   install from a URL, no "paste a link to add a lane", and no update
   channel for lanes alone. Argus will not add one.
2. **Every lane is reviewed before it is merged.** A maintainer reads every
   line of the Python and the JS. Every later change to a merged lane gets
   the same review.
3. **Nothing loads code at run time.** The checker refuses `eval`, `exec`,
   dynamic imports, `pickle`, JS `eval`/`Function`/`import()`, and network
   calls from the page. What review reads is what runs.
4. **No automatic installs.** Argus never downloads or installs a lane by
   itself, and no lane may download or install code.
5. **Your machine, your call.** You can copy your own lane files into your
   install folder to test them ([AUTHORING.md](AUTHORING.md#try-it-on-your-board)).
   That is you running code you chose. Argus won't do it for you, and the
   next update removes the copy.

## What review checks

`scripts/check-lane.py` runs in CI on every pull request that touches a
lane. It catches mechanical problems so the reviewer can focus on intent.
Passing it is required, but it is not approval.

The checker verifies that:

- the manifest is valid, and the code does nothing it doesn't declare
  (`network`, `ssh`, `subprocess`, file reads and writes)
- every internet host the code names is listed in `endpoints`
- no machine or personal data is in the code (IPs, MACs, LAN names, home
  paths, emails, plus your own config values when you run it locally)
- banned constructs are absent: code loading, shell strings, native calls,
  browser storage, page-side network, reaching outside the tile, calling
  host APIs other than `lane_cmd` to itself
- the lane respects the lock, and its JS survives a hot reload

The maintainer then checks that:

- the lane does what its description says, and nothing else
- every endpoint is legitimate, needed and HTTPS, and no data the user
  didn't expect leaves the machine
- `command()` keeps a fixed list of operations, and nothing from the page
  reaches a shell, a path or a URL unchecked
- `shows_when_locked: true` really shows nothing personal
- config reads outside the lane's own `lane_settings` block are justified
- there are no new dependencies (those need a separate discussion)
- the PR touches only the lane's two files, plus at most one `manifest.py`
  line. Board code changes go in their own PR

Maintainers may decline a lane, ask for changes, or remove a merged lane
that stops meeting these rules.

## What permissions are, and are not

Manifest permissions are **labels for review and for users**: an honest,
checked list of what a lane does. They are not enforced at run time. A lane
that declares only `commands` is technically able to do anything Python
can. Review is what stops that.

## CI safety

The checker **never imports or runs a lane's Python**. It reads the syntax
tree. It does run the lane's JS in a bare `node` `vm` context to test hot
reload. That context is not a security boundary, so the workflow runs on
`pull_request` (read-only token, no secrets) and never on
`pull_request_target`.

## Reporting a bad lane

If a lane does something it shouldn't, open a GitHub issue. For anything
that could hurt users, use the repository's private security advisory
instead of a public issue.
