# Argus Pocket

Pocket is a read-only phone view of your Argus board. It is **optional**: the board runs fine without it. It needs a free Cloudflare account, because the phone page and its data live in a small relay (a Cloudflare Worker) in **your own** account.

```
Your PC (board)                     Your Cloudflare account         Your phone
pocket thread --HTTPS POST-->  argus-pocket Worker + KV  <--HTTPS GET--  Pocket page
  every 5 min                      (you deploy it)                 (home-screen app)
```

- **No open ports.** The board only makes outgoing HTTPS requests, the same as a browser does.
- **Read-only.** The Worker has no route back to your board. The phone page has no buttons that do anything.
- **Your account.** Nobody else, the Argus project included, runs or can read your relay.

## What the phone sees

- **Board:** live or silent. If no push has come in for 15 minutes the page shows BOARD SILENT, which usually means the PC, the board or the internet connection is down.
- **Tiles:** one per machine (this PC, NAS, Pis, Linux boxes), each OK, WARNING, DOWN, NO DATA or OFF, with uptime. Tool tiles such as MARKET, FILES and notes are left out.
- **Alarms:** rulebook and sentry alarms from the last 24 hours, at most 10, each marked open, ACKED or CLEARED.
- **VIRGIL:** his latest take on an alarm. Never his chat.

### What never leaves your PC

IP addresses, MAC addresses, host names, SSH and Windows account names, drive serials, raw metrics, and anything about money or markets.

The snapshot is built from an allowlist, field by field. Every piece of free text is then scrubbed: known hosts and users from your `config.json`, IP and MAC patterns, `user@host`, `C:\Users\<name>` and serial-looking tokens are all replaced. Any line that mentions prices, currencies, your portfolio or market words is dropped entirely. The Worker then rebuilds the snapshot again from its own allowlist, as a second guard.

## Set it up

You need:
- [Node.js LTS](https://nodejs.org), which gives you Cloudflare's `wrangler` tool.
- A free [Cloudflare account](https://dash.cloudflare.com/sign-up). You can also create it during setup.

Then:
1. On the board, press **POCKET** (header) > **SET UP**. A terminal tab opens on the board. You can also run `python lanes\pocket_setup.py` yourself, or say yes to Pocket at the end of `argus_setup.py`.
2. Follow the steps:
   - Log in to Cloudflare in the browser window it opens. Argus never sees your password.
   - Accept or change the Worker name (`argus-pocket`).
   - New Cloudflare accounts are asked to pick a `workers.dev` subdomain once.
3. The setup creates the KV namespace and deploys the Worker. It then makes a new push token, checks that a test snapshot goes out and comes back, and turns Pocket on. The board starts pushing within a minute, with no restart needed.
4. Press **POCKET > PAIR PHONE**, type a name, and scan the QR code with your phone's camera.
5. In the phone's browser, choose **Add to Home Screen**.

Each phone gets its own token. The QR link carries it in the `#` part of the URL, which browsers never send to any server. The page saves it on the phone and removes it from the address bar. The relay only ever stores a SHA-256 of the token.

## Manage it

The **POCKET** panel shows:
- push status
- when the last push happened
- how many writes are left today

From the panel you can:
- turn pushing **OFF** or **ON**
- **PUSH NOW**
- **RE-RUN SETUP**, which repairs a broken install or rotates the push token (paired phones keep working)
- pair more phones (up to 10)
- **REVOKE** any phone

To remove Pocket completely, run `python lanes\pocket_setup.py --remove`. It deletes the Worker and the local token and turns Pocket off. The KV namespace is kept; delete it in the Cloudflare dashboard if you want.

## Free-tier budget

Cloudflare's free tier allows **1,000 KV writes a day**. Pocket's usage:
- One write per push, every 5 minutes, which is 288 a day.
- At most one extra push a minute when an alarm or tile changes.
- Pairing or revoking a phone costs one write.

The board stops itself at **600 writes a day**. Pushing resumes the next day, and the phone shows BOARD SILENT meanwhile.

The relay never calls KV `list()`. Each phone refresh costs two KV reads, out of a free allowance of 100,000 a day.

You can make pushes less frequent with `"pocket": {"interval_s": 600}` in `config.json`. The minimum is 120.

## Files

| Where | What |
|---|---|
| `config.json` → `"pocket"` | `enabled`, `url`, `interval_s` |
| `%APPDATA%\Argus\pocket\secrets.json` | The push token. Keep it private. |
| `%APPDATA%\Argus\pocket\worker\` | Your filled-in copy of the Worker that setup deployed |
| `state\pocket-budget.json` | Writes used today |
| `state\notices.json` | Your answer to the one-time Pocket notice |
| `pocket\worker\` (repo) | The Worker source and wrangler template |
| `lanes\pocket.py` | Snapshot, scrubber, push thread, POCKET panel |
| `lanes\pocket_setup.py` | The guided setup |
| `lanes\pocket_qr.py` | A small QR encoder for pairing |

## Tests

- `python tests\test_pocket.py` covers the allowlist and scrubber, tiles, alarm grouping, the write cap, the notice and the QR code. It makes no network calls.
- `python tests\test_pocket_worker.py` is a full round trip against the real Worker code running locally under `wrangler dev`, with local KV and nothing deployed.
