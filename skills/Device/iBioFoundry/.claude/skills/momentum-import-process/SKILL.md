---
name: momentum-import-process
description: Upload generated Momentum experiment script `.txt` files to the target Momentum host and import them through the B-machine desktop agent workflow. Use when a local experiment script has already been generated and needs to be transferred to the target host, queued for import, and polled until completion.
when: Use after a Momentum experiment script `.txt` file has been generated and needs to be uploaded to the target Momentum host, queued for desktop-agent import, and polled until completion.
---

# Momentum Process Import

Use this skill after a Momentum experiment script `.txt` file has already been generated and needs to be uploaded to the target host and imported into Momentum through the B-machine desktop agent.

## Default Endpoints

- B host: `IB_MOMENTUM_SSH_HOST` (defaults to `100.65.75.32`)
- SSH account: `IB_MOMENTUM_SSH_USERNAME` (defaults to `admin`)
- SSH password: `IB_MOMENTUM_SSH_PASSWORD` (no default; the bundled script stops and names the
  variable when it is unset)
- Default remote root: `D:\IB`
- Recommended remote script directory: `<remote-root>\process_scripts`
- Recommended queue import script: `<remote-root>\import-process.ps1`
- Recommended job query script: `<remote-root>\get-import-process-job.ps1`
- Default timeout: `120` seconds
- Poll interval: `2` to `3` seconds

## Station Credentials Live In The Device .env

The station's credentials are not written into any script, and not into this document. They sit in
the device directory's `.env` (`skills/Device/iBioFoundry/.env`, an administrator's file that is
never committed), and the server environment overrides it:

| Variable | Used for |
|---|---|
| `IB_EVO_USERNAME`, `IB_EVO_PASSWORD` | the `FreedomEVO` device entry inside a Momentum script |
| `IB_MOMENTUM_SSH_HOST`, `IB_MOMENTUM_SSH_USERNAME`, `IB_MOMENTUM_SSH_PASSWORD` | reaching the B machine over SSH/SFTP |

A generated Momentum script therefore carries `UserName = ''` and `UserPass = ''` in its
`FreedomEVO` entry. **That is correct and expected.** The bundled script fills those two fields from
the `.env` into a temporary copy and uploads that copy; the generated file in the mission's artifact
directory stays empty, so neither the run's output nor the chat record holds a credential.

So: do not fill those fields in by hand, do not ask the user or an administrator for the values, do
not treat the empty fields or the filled upload as a problem, and do not pause or abandon the import
over either. If a credential really is missing, the bundled script stops and names the variable —
report that variable name and nothing else.

## Remote Root Override

By default this skill assumes the remote file layout lives under `D:\IB`. If the user explicitly provides another root directory such as `D:\AI_IB`, keep the same internal structure and remap the paths as:

- Script directory: `<remote-root>\process_scripts`
- Import script: `<remote-root>\import-process.ps1`
- Job query script: `<remote-root>\get-import-process-job.ps1`
- Desktop agent startup script: `<remote-root>\start-agent.ps1`

If the user gives a custom root, prefer passing `--remote-root <path>` to the bundled script. Only pass `--script-root`, `--importer`, or `--job-query` separately when the remote layout is not uniform.

## Required Preconditions On B

State these prerequisites before running the import, because the queued job still depends on the B-machine desktop session:

- B is logged into the Windows desktop
- B is not locked
- Momentum is already open
- The local desktop agent is already started on B with:

```powershell
powershell -ExecutionPolicy Bypass -File <remote-root>\start-agent.ps1
```

Do not call `<remote-root>\run-local-import.ps1` directly from A over SSH. GUI automation must be executed by the B-machine desktop agent, not by the SSH session.

## Preferred Workflow

1. Confirm the local `.txt` script exists and keep only its basename as the remote script name.
2. Resolve the remote root. Use `D:\IB` by default, or a user-specified root if provided.
3. Upload the `.txt` file to `<remote-root>\process_scripts` on `100.65.75.32`.
4. Queue the import job by calling `<remote-root>\import-process.ps1 -ScriptName <file name>`.
5. Poll `<remote-root>\get-import-process-job.ps1 -JobId <jobId>` every `2` to `3` seconds until:
   - `status = completed` and `exitCode = 0`, or
   - `status = failed`, or
   - the overall timeout expires
6. Parse the returned `jobId`.

## Success And Failure Rules

- Success: `status = completed` and `exitCode = 0`
- Failure: `status = failed`
- Continue polling: `status = queued` or `status = processing`
- Timeout: stop polling after the configured timeout, usually `120` seconds

When a job fails, inspect:

- `status`
- `exitCode`
- `error`

## A Finished Import Is The End Of The Job

When every script's import job comes back with `status = completed` and `exitCode = 0`, the work this
skill was asked for is **done**. Report each script's file name and `jobId`, say plainly that nothing
has been started on the instrument, register the step as succeeded, and stop there.

Do not take any further step to "confirm" or "verify" the import: no Momentum Web Services call, no
work-queue query, no work-unit lookup, and above all no launching a process. The import job's own
`completed` / `exitCode = 0` is the confirmation, and this station's Momentum answers no web API — the
queue can only be seen on the B machine's own screen. Querying it is not a missing step; leaving it
out is correct.

Go further only when the user asks for it in a new instruction of their own.

## Bundled Script

Prefer the bundled script for real uploads because it fills the `FreedomEVO` credentials from the device `.env`, and handles password SSH/SFTP, queue submission, and polling:

```bash
python3 .claude/skills/momentum-import-process/scripts/upload_and_import.py path/to/script.txt
```

Useful options:

```bash
python3 .claude/skills/momentum-import-process/scripts/upload_and_import.py path/to/script.txt --timeout-seconds 180
python3 .claude/skills/momentum-import-process/scripts/upload_and_import.py path/to/script.txt --poll-seconds 3
python3 .claude/skills/momentum-import-process/scripts/upload_and_import.py path/to/script.txt --remote-name custom_name.txt
python3 .claude/skills/momentum-import-process/scripts/upload_and_import.py path/to/script.txt --remote-root 'D:\AI_IB'
python3 .claude/skills/momentum-import-process/scripts/upload_and_import.py path/to/script.txt --dry-run
```

Run it with `python3` on the chat host, where `paramiko` and `python-dotenv` are already installed. `skills-env` is the A-machine Windows environment; use it only there, and install `paramiko` first if it is missing.

## Raw SSH Form

Queue the import task after the file has already been uploaded to `<remote-root>\process_scripts\single_plate_enzyme_assay.txt`:

```bash
ssh admin@100.65.75.32 "powershell -ExecutionPolicy Bypass -File <remote-root>\import-process.ps1 -ScriptName single_plate_enzyme_assay.txt"
```

Query the task state:

```bash
ssh admin@100.65.75.32 "powershell -ExecutionPolicy Bypass -File <remote-root>\get-import-process-job.ps1 -JobId <jobId>"
```

## Queue Result Interpretation

Queue submission returns JSON like:

```json
{
  "status": "queued",
  "message": "Job created.",
  "jobId": "<jobId>",
  "script": "single_plate_enzyme_assay.txt",
  "timestamp": "2026-04-15T19:56:02"
}
```

Completed job query returns JSON like:

```json
{
  "jobId": "<jobId>",
  "agentVersion": "2",
  "type": "import-process",
  "scriptName": "single_plate_enzyme_assay.txt",
  "scriptPath": "<remote-root>\\process_scripts\\single_plate_enzyme_assay.txt",
  "requestedAt": "...",
  "startedAt": "...",
  "completedAt": "...",
  "exitCode": 0,
  "status": "completed",
  "queueFile": "<remote-root>\\queue\\done\\<jobId>.json"
}
```

Treat `status = failed`, nonzero `exitCode`, or timeout as a failed import.
