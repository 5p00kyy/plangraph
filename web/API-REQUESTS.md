# API requests from the web UI

Nothing blocks the UI today; these would make it better. The UI works around each one.

1. **`GET /api/plans` should include `mtime` for the last *successful* parse and a `path` that is
   always vault-relative with forward slashes.** Works today. Listed so it stays that way.
2. **`POST /api/apply` should return the fresh `base` (and optionally the whole refreshed view).**
   The UI refetches `/api/plan` after every write (one extra round trip) to get the new `base`
   hashes. Returning `base` from apply would let undo be a single request.
3. **`/api/apply` `effects` for `remove`:** `removed` holds ids but the titles are gone from the
   new view, so the "Removed" row can only show ids. Include `{id, title}` pairs.
4. **`/api/suggest` should stream or return a job id.** It blocks 20-60 s; the UI shows a spinner
   with an elapsed timer and cannot cancel the server-side request (it only ignores the answer).
   A `POST /api/suggest` -> `{job}` + `GET /api/suggest/{job}` would allow real cancel and progress.
5. **`GET /api/events` `changed` payload** is the new `base` map. A `files` list of which file changed
   would let the UI say *what* was edited ("Plan.md updated from disk") instead of only that it was.
6. **Per-node `live` for non-leaf nodes**: parents with `card`/`branch` set get `live`, but git
   ahead/behind is only useful on leaves in practice; no change needed, just confirming the UI
   shows whatever is present.
7. **A `DELETE`-like `unlink` that reports inherited dependencies.** Edges lifted from a parent's
   `needs::` onto its children cannot be removed from the child. The UI explains this in a toast
   and asks the user to open the declaring node. An `edges[].declared_on` field would let it jump
   straight there.
8. **Vault name for `obsidian://`**: the UI hardcodes `vault=vault` (per the brief). Exposing the
   vault folder name in `/api/plans` would remove the hardcode.
