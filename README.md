# codeseek

Search code by what it does, not by what it is called.

```
$ codeseek find --root ../pgqueue --lines 4 "stop when the process gets a signal"
src/pgqueue/worker.py:169  Worker._listen
    def _listen(self) -> None:
        """NOTIFY only shortens the wait. Polling still finds every job if a signal is lost."""
        while not self._stop.is_set():
            try:
    ... 8 more lines

src/pgqueue/worker.py:76  Worker.stop
    def stop(self) -> None:
        """Take no new jobs. run() returns once the current ones have finished."""
        self._stop.set()
        self._wake.set()
```

(The first two results. The better one is second here, and that is normal: see [Results](#results).)

![The web page: a question in plain words, and the function that answers it](docs/search.png)

It runs on your machine. No server, no API key, and no code leaves your computer.

## Try it

```bash
uv sync
uv run codeseek find --root ~/projects/shop "retry a failed request"
uv run codeseek callers --root ~/projects/shop send_mail      # who calls this?
uv run codeseek serve --root ~/projects/shop                  # web page on http://127.0.0.1:8007
```

The first run downloads a small model (about 70 MB) and reads all files. After that, only changed
files are read again. Python, TypeScript, JavaScript, Go and Java work.

`--json` gives output for other programs, for example for a coding agent or an editor.

## How it works

```
files ── tree-sitter ──> functions, methods, types ──┬── words (SQLite FTS5) ──┐
                                                     └── meaning (BGE-small) ──┴── one list
```

- **Pieces follow the syntax.** Many tools cut files every 50 lines, in the middle of a function. Here,
  each function is one result. A class is shown without the bodies of its methods, because they
  are results of their own.
- **Names are split.** `parseHTTPDate` and `parse_http_date` both match "parse http date".
- **Two searches.** The search by words finds exact names. The search by meaning finds "delete old files"
  when the code says `purge_expired`. The two lists are merged with reciprocal rank fusion.
- **One file.** Words, vectors and calls are in one SQLite file in your cache folder, not in your
  repository.

## Results

Most examples in a README are chosen by the author. So I used code that I did not write: 24 modules of
the Python standard library. I removed all docstrings, and searched with the first sentence of 600 of
them. Only the code itself can match. 300 questions chose the mix of the two searches. The table shows the
other 300.

| Search by | First place | First five | First ten | Median time |
|---|---|---|---|---|
| words | 31% | 55% | 62% | 2 ms |
| meaning | 49% | 76% | 84% | 18 ms |
| both (what you get) | 46% | **77%** | **85%** | 31 ms |

Reading the 24 modules (70 files, 3,158 functions and types) took two minutes on a laptop, and 11 MB. The
second run, without changes, took 8 ms.

Run it: `uv run python evals/run.py`

**What I learned:** "hybrid search is better" is not a law. My first version gave both lists the same
weight, and it was clearly worse than the search by meaning alone: 41% against 50% in first place. The
practice questions chose a weight of 16 to 1, the highest that I tried. Even so, the mix is only as good
as meaning alone for questions in plain words.

The search by words stays for another reason: people also search for names. If you type the exact name of
a function, it comes first. This test does not measure that.

## Limits

- "Who calls this?" compares names and not types. `save` finds every call of something named `save`.
- All vectors are compared one by one. That is fast for tens of thousands of functions, but not for
  millions.
- Code outside of functions and types is not indexed, for example a script with only top-level lines.
- The model was made for general English text, and not for code.
- The web page has no password. It listens only on your own machine and checks the host name, so other
  web pages in your browser cannot read your code.

## Development

```bash
uv run pytest
```

16 tests, 96% line coverage, `mypy --strict`. MIT license.
