# LedgerX

Windows desktop trial-balance viewer based on the supplied LedgerLive design and Accurate calculation logic. The month-cards slide has been removed. On startup, choose the root containing the company/year folders, scan, and select the exact MDB to open. Files are discovered dynamically; backups are never chosen automatically. Restart the app to select another database.

The selected MDB is copied to a temporary snapshot and read, never edited. `Company`, `AccMst` and `AccBom` are required; amounts follow the supplied app's leaf-only calculation. The local SQLite database stores the trial balance cache, aliases and folder settings. It is placed next to the executable when writable, or under `%LOCALAPPDATA%\LedgerX`. Keep backups of this database. An MDB that is changing during the copy may need to be retried; for reliable accounting, reconcile the results against Accurate before use.

The executable requires Windows and the Microsoft Edge WebView2 runtime. Access database format support is limited by `access-parser`; not all MDB variants are supported. No financial data or database files are included in the build. For development: `pip install -r requirements.txt` and `python main.py`. Tests: `python -m unittest discover -s tests -v`.

The Windows GitHub Actions workflow builds an executable artifact. This repository is private; release links require repository access. A Windows build and real source database reconciliation are necessary before production use.
