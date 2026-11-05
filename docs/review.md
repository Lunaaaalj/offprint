# The review queue

A paper that fails QA isn't sent to the Kindle. `offprint convert` keeps it in a queue, with everything needed to repair it, and goes on to exit 3 as before. A person decides what happens next: nothing here starts an agent, sends email or uses the network.

```sh
offprint review list               # the papers waiting, with the checks that failed
offprint review show ID            # the QA report, and where the evidence is
offprint review prompt ID          # the brief for a repair
offprint review retry ID           # convert it again, after a repair
offprint review retry --all
offprint review dismiss ID         # take it off the list; its files stay
```

The start of an ID is enough, if only one paper has it.

## What an entry holds

The queue is in `~/.local/share/offprint/review/`, or under `$XDG_DATA_HOME`. `OFFPRINT_REVIEW_DIR` puts it somewhere else. Each paper has one directory:

| File | What it is |
|---|---|
| `source/` | A copy of the source, with the images a JATS file refers to. |
| `ir.json`, `assets/` | What reached the renderer. |
| `registry.json` | What `offprint resolve` knew about the paper, if it did. |
| `book.epub`, `qa.json`, `qa.md` | The book and its report. |
| `previews/` | Renders of the flagged pages ([preview.md](preview.md)). |
| `crops/` | The flagged places in a PDF. |
| `profile.yaml` | The publisher profile, as it was. |
| `entry.json` | The queue's own notes. Its format can change. |
| `resolved/` | The book that passed, after a successful retry. |

A paper is known by its DOI, its arXiv id and the content of its source, whichever are known, and never by the path of a file. Converting it again replaces its evidence, and closes the entry if it passes.

What can't be made is noted in the entry and in the brief, and doesn't lose the paper: renders need Chromium, and crops need a source with pages. The images of a JATS file are copied only if they're local and inside its folder, up to 100 MiB.

## Repairing a paper

Many papers need no repair, only metadata. If the report says `meta.required: the paper has no license`, run the `offprint resolve` command it names, then `offprint review retry ID`. A retry reads the resolver's cache again.

For the rest:

1. Look at `offprint review show ID` and the renders.
2. File an issue for the defect, and make its branch, `NN-short-slug`, in a clean clone of offprint.
3. Give the brief to a coding agent, or follow it yourself. With Claude Code, in that clone:

   ```sh
   claude -p "$(offprint review prompt ID)"     # or paste the brief into a session
   ```

   The brief has the failed checks with their places, the crops, the profile, what earlier failures of the same kind taught, and the rules: a regression test from a minimal reproduction, and a new QA check if the failure was silent.
4. Review the change and open a PR with a [Conventional Commit](https://www.conventionalcommits.org/) that closes the issue.
5. Once it's merged and installed, run `offprint review retry --all`.

The brief quotes the paper, and a paper can hold anything. The brief tells the agent to treat it as data. Run the agent with the permissions you'd give a stranger's pull request.

## What a retry does

It converts the entry's copy of the source, with the code as it is now and:

- the profile you gave with `--profile`, at its original path, so that an edit there counts, or the entry's copy if it's gone. Without one, offprint chooses from its own profiles again;
- the resolver's current record of the paper, under the identifier you converted or any other it has, or the one kept in the entry.

A book that passes is in `resolved/`, with its report beside it, so `offprint send` takes it. A book that still fails replaces the evidence. If the conversion itself fails, the entry stays as it was, and so does a paper that was dismissed while the retry ran. Exit codes: 1 if a conversion failed or an entry can't be read, 3 if a paper still needs review.
