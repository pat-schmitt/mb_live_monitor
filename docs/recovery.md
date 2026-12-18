# Recovery: a glacier stopped updating

> Work in progress: the commands referenced here arrive with the pipeline
> PR. The structure of this page (one section per status) is fixed.

Start with

```bash
mblm status <glacier.yml>
```

and look at the state of each step. Then follow the section below.
Everything the monitor writes is atomic and backed up, so no step can be
made worse by running it again.

## `forcing:<source>` is `failed` or `stale`

The source could not be reached or delivered nothing new.

1. Check the log in `<glacier>/logs/` for the error (network, API change,
   credentials).
2. Run the update by hand: `mblm forcing update <glacier> <source>`.
3. Gaps up to the source's limit are filled automatically from older runs
   at the next successful update. Longer gaps: `mblm forcing backfill
   <glacier> <archive_source> --from <date>`.
4. The previous version of the file is in `historical_climate_old.nc` if
   the new one looks wrong.

## `run:<run>:historical` is `waiting`

The forcing for the day was incomplete when the run was due. Nothing to do
once the forcing is fixed; otherwise `mblm run historical <glacier> --run
<run> --date <date>`.

## `run:<run>:historical` is `failed` (model error)

1. Read the traceback in the log.
2. The last valid state is kept; list them with `ls runs/<run>/state/`.
3. Rerun from a known good state: `mblm restart <glacier> --run <run>
   --from-date <date of a valid state>`. This reruns every day since then.

## State rejected (`state_implausible`)

The model produced a state outside the plausible ranges; it was renamed to
`state_<date>.invalid.<ext>` with the reason in a `.txt` next to it and
**not** used. Inspect it, fix the cause (bad forcing values, calibration),
then `mblm restart ... --from-date` as above.

## No state at all (`state_missing`)

Only after a fresh setup or if the state directory was deleted: create the
first state per `docs/models/<model>.md`, then `mblm run daily`.

## `smb:<run>` or `figures` failed

These steps only read model output and write derived files. Rerun them:
`mblm smb <glacier> --run <run>` and `mblm figures <glacier>`.

## Corrupt files

* `status.json` corrupt: it is moved to `status.json.corrupt` and started
  afresh automatically.
* A netCDF file does not open: replace it by its `_old` companion or by the
  newest file in the matching `archive/`, then rerun the step.
