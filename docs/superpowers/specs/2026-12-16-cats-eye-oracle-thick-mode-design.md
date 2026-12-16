# cats-eye: Oracle thick mode for a connection

Date: 2026-12-16. Status: approved by the owner on 2026-12-16 ("approved").

This note adds to the stage 4 design (`2026-12-16-cats-eye-stage-4-sql-design.md`). Its section 7 said that if thin mode could not reach the owner's databases, "thick mode becomes a small follow-up". That is now the case, and this is that follow-up.

## Why

On the target PC, `connections test` against both of the owner's everyday Oracle databases said:

`the database said: DPY-6005: cannot connect to database (…). DPY-3001: Native Network Encryption and Data Integrity is only supported in python-oracledb thick mode`

Those databases require Oracle's native network encryption. python-oracledb's thin mode, which cats-eye uses today, cannot do it. Its thick mode can, through the Oracle Client libraries (Instant Client), which the target PC already has.

Other Oracle tools on the same PC connected in "thin" mode. That proved nothing here: their thin mode is the Java driver, which supports the encryption.

## Approaches

1. **Chosen: a per-connection switch.** An Oracle connection can say "thick mode", with an optional Oracle Client folder. Thin stays the default, so nothing changes for a connection that works today. The setting sits with the connection, like its TNS folder, so Test and `doctor` agree with the jobs.
2. **One cats-eye-wide setting.** Fewer fields, but it would force thick mode on every Oracle connection, and a setting outside the connection would be one more place to look.
3. **Thick mode always for Oracle.** It would need the Oracle Client on every PC, which is not true of the Macs or of a fresh install.

## The design

- **Two new fields on a connection**, Oracle only:
  - **thick mode:** on or off. Off unless set, and kept only when on.
  - **client folder:** the full path of the Oracle Client libraries, optional. When it is blank, the driver looks where it always does, on Windows the `PATH`.
- **Refusals,** in the module's usual words:
  - thick mode or a client folder on a connection that is not Oracle: `thick mode is not used by a PostgreSQL connection` (the same refusal as any other field a kind does not use);
  - a client folder without thick mode: `a client folder goes with thick mode`;
  - a client folder that is not a full path: `the client folder must be given as a full path`.
- **The command line:** `connections add` and `change` take `--thick` and `--client-folder <path>`.
- **The description:** `Oracle, TNS name WH, thick mode (client C:\Oracle\instantclient), as report_user`, or `…, thick mode, as …` with no client folder. It is shown in `connections list` and the SQL program's "connecting" line.
- **The SQL program:** for a thick connection, the engine is made with SQLAlchemy's `thick_mode` argument, which calls `oracledb.init_oracle_client`.
  - It holds `lib_dir` = the client folder and `config_dir` = the TNS folder, leaving out whichever is not set.
  - In thick mode the TNS folder goes there, not into the connect arguments.
  - Thin connections are made exactly as before.
- **A client that cannot be loaded:** SQLAlchemy calls `init_oracle_client` while it builds the engine, so that is where the failure comes. Oracle's own message, such as `DPI-1047: Cannot locate a 64-bit Oracle Client library: …`, is said as one line: `the Oracle Client could not be loaded (from <client folder> | from PATH on Windows | from the system's library search path elsewhere): <the driver's message>`. Only the driver's own errors are said this way; any other failure is said as what it is. A missing `oracledb` module is still said as a missing driver, as before. Test, `doctor`, the export's run output and the check's log all show this line, as they show any reason.
- **Tests:** they need no Oracle driver or client, so they pass on the Macs and Windows. They cover:
  - the fields kept and read back;
  - the refusals;
  - the description;
  - the arguments handed to SQLAlchemy, through a pure function as `url_for` is tested;
  - the "could not be loaded" line, with the engine maker standing in;
  - the CLI options.

## To confirm on the target PC

1. Switch both existing connections to thick mode with the client folder `C:\Oracle\instantclient`, then run `connections test`. This is the real check that the encryption now works.
2. Oracle's documentation says a set `ORACLE_HOME` can stop Instant Client from loading, and the target PC sets one at user level. Naming the client folder explicitly makes the driver load exactly that folder. If it still fails, the error says so plainly, and changing the program's environment becomes the next step.
3. Thick mode reads the client's `sqlnet.ora` from the TNS folder (or `TNS_ADMIN`). The encryption needs the client to accept it, which is Oracle's default.

## Left to the builder

- The fields' Python names (for example `thick: bool | None`, `client_folder: str | None`).
- Where the "could not be loaded" wording is made: around engine creation in `sql.py`.
- The exact words of the CLI help.
