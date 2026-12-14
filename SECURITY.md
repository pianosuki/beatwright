# Security

## Supported versions

Only the latest published `beatwright` and `beatwright-engine` release receives
security fixes. Upgrade to it before reporting an issue.

## Reporting a vulnerability

Report privately through the repository's **Security** tab. Include the
Beatwright version, the operating system and the smallest project that
reproduces the issue. Leave out private audio, artwork and credentials.

We acknowledge reports within three working days and assess them within ten. We
fix confirmed issues in the next release and credit the reporter unless they ask
us to omit their name.

## Trust model

Review project code before running it. A worker runs Python with your
permissions and environment. It has process group, memory, CPU and process
limits, but it can still access your files and the network.

- `preview` requires `--trust` to compile a project's Python. You can inspect
  files with `inspect`, `validate`, `lyrics` and `preview --timeline` without
  executing project code.
- The two local servers accept only loopback clients. They validate the Host
  header and browser origin and refuse client-supplied filesystem paths.
- Open the URL printed by `lyrics`. Each run uses a fresh token. The first visit
  stores it in an `HttpOnly` cookie. Every route requires it.
- The preview trusts other processes on the computer. Another local account can
  read project files through the running preview. Close the preview before other
  users can log in.
- Beatwright refuses symlinks for managed files and directories. It replaces
  backups without following links. The lyric editor serves only media inside the
  project. These checks apply to Beatwright's own operations.
- Optional lyric timing runs a separate local Python worker. Setup downloads a
  managed interpreter, hash-locked wheels and verified model files. Timing does
  not upload recordings or lyric sheets. The
  [audio cache](docs/reference/lyrics-editor.md#local-models) can contain
  isolated vocals. Keep it private.
- Set `BEATWRIGHT_INPUT_MIB`, `BEATWRIGHT_EXTERNAL_MIB`, `BEATWRIGHT_LEASED_MIB`
  and `BEATWRIGHT_TIMEOUT_SECONDS` to cap a project's resource budgets. A
  project can lower these limits but cannot raise them.
