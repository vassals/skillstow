# SkillStow

**Ship the whole Agent Skill, not just `SKILL.md`.** SkillStow checks your skill's local links, builds a reproducible ZIP, and compares a ZIP with its source so missing assets, changed files, and lost executable bits don't slip into a release.

[Try the demo](https://vassals.github.io/skillstow/) · [Agent Skills specification](https://agentskills.io/specification)

## Quick start (30 seconds)

You need Python 3.10+ and Git. Run these commands in a terminal:

```sh
git clone https://github.com/vassals/skillstow.git
cd skillstow
python -m venv .venv
. .venv/bin/activate  # PowerShell: .\.venv\Scripts\Activate.ps1
python -m pip install .
skillstow pack examples/meeting-brief
skillstow verify meeting-brief.zip --against examples/meeting-brief
```

The first command that uses SkillStow creates `meeting-brief.zip`. The second checks the archive against the four source files:

```text
Verified meeting-brief: 4 files, 2003 bytes
SHA-256: dbfe1495899051805b604221be84cdf779fb6b37aa45bdcb0b62e9c4fca09c37
```

You can also run `python -m skillstow` instead of `skillstow`.

## Why this exists

An Agent Skill can work in a full checkout and fail after someone installs it. For example, [a published skill pointed to files outside its own folder](https://github.com/n8n-io/skills/issues/44), and [another installer dropped supporting files and executable bits](https://github.com/NousResearch/hermes-agent/issues/82657). A standalone ZIP should carry the same files you reviewed, under the folder layout expected by [Claude's custom-skill upload](https://claude.com/docs/skills/how-to#package-your-skill).

Use a spec validator such as [skills-ref](https://github.com/agentskills/agentskills/tree/main/skills-ref) for full metadata conformance. Use SkillStow to answer a different question: **does the archive actually contain what this skill needs?**

## Commands

| Command | What it does |
| --- | --- |
| `skillstow check DIR` | Check `SKILL.md`, referenced files, and portable paths without writing an archive. |
| `skillstow pack DIR [-o FILE.zip]` | Run the same checks and write a ZIP outside `DIR`. The default is `./<skill-name>.zip`. Existing output isn't overwritten. |
| `skillstow verify FILE.zip` | Inspect an existing ZIP in memory, without extracting or running any of its contents. |
| `skillstow verify FILE.zip --against DIR` | Compare member paths, file bytes, and executable bits with the source directory. Use this to catch even unlinked files missing from an archive. |
| `skillstow verify FILE.zip --sha256 HEX` | Require an exact archive digest. Combine it with `--against` when you have both a trusted digest and the source. |

Add `--json` to any subcommand for a schema-versioned report. It includes diagnostics and, once the input can be read, an inventory of paths, sizes, per-file SHA-256 digests, and executable flags. The archive digest is included when available. Exit codes: `0` for success, `1` for a check failure, `2` for usage or I/O errors.

### Catch a missing file before shipping

If `SKILL.md` links to `references/agenda.md` but the file wasn't included:

```text
MISSING_REFERENCE SKILL.md:5: 'references/agenda.md' is not in the bundle.
```

If the ZIP is otherwise valid but a file or executable bit has been lost, `verify --against` reports why it differs, for example:

```text
MISSING_MEMBER references/notes.txt: Expected file is missing from ZIP.
MODE_CHANGED scripts/run.py: Executable bit differs from source.
```

### Know what ships

- **Links:** Checks local CommonMark links and images (including reference-style links), and inline code spans that contain exactly one path under `scripts/`, `references/`, `assets/`, `examples/`, or `templates/`. References resolve relative to the Markdown file. Errors point to the source paragraph or block. Fence contents, raw HTML attributes, arbitrary shell commands, headings/anchors, and external destinations aren't checked.
- **Files:** Includes regular files, even when nothing links to them. Ignores dot-prefixed entries, `__pycache__`, `.pyc`, and `.pyo` inside the skill. Empty directories aren't shipped. Rejects symlinks, special files, and paths that collide by case or Unicode normalization. Dot-prefixed *parent* folders, such as `.agents/skills`, are fine.
- **ZIPs:** One named skill folder; stable member order; fixed timestamps; no compression to avoid platform-specific compressor output. Identical paths, bytes, and executable flags produce identical ZIP bytes. Windows can't infer POSIX executable bits from a source directory; build on Linux or macOS when those bits matter. The output directory must support hard links so SkillStow can publish the ZIP without overwriting an existing file.
- **Scope:** No network or model calls, no install step for a skill, no script execution, and no secret or behavior scanner. Review the inventory before sharing it. Limits: 32 MiB of file data, 40 MiB of ZIP input, 4,096 paths, 512 KiB per Markdown file. Encrypted archives and compression other than stored/deflate are not supported.

## Repository layout

```text
src/skillstow/           CLI, archive reader/writer, and reference checks
examples/meeting-brief/  Example skill with a guide, template, and runnable checker
tests/                   CLI and archive integration tests
docs/                    GitHub Pages demo and sample archive
.github/workflows/       Test and lint workflow
```

Run the test suite with `python -m unittest discover -s tests -v` after installing the project. Build binaries are not required. Licensed under [MIT](LICENSE).

## Support

If SkillStow saved you some time and you'd like to support development, use the address for the matching network.

| Network | Address |
| --- | --- |
| EVM (ETH/BNB/USDC/USDT) | `0x4270576a87DA56553394cB18f83893d076db7037` |
| Solana (SOL / USDC SPL) | `C77QsYWRUedfQ1US7CrQWzsEkR6WrHhEFeVWYrxEdjVt` |
| Tron (USDT TRC-20) | `TEm6brM8ah5VPL2Hn3q69EUWmozxrqGjBm` |
| Bitcoin (BTC) | `bc1q6pmkcmmsg6txjhcqfnqqz03ag40qdx5kmsel83` |
