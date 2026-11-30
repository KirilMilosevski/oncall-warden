# Security

Warden is a reference implementation run by one operator. It has no support promise. Read the [known gaps](docs/architecture.md#known-gaps) first: some are accepted, and some are open or not tested. A path that let the bots user become root is fixed (2026-11-29); the new gateway unit has run on two real servers, and the upgrade and restore scripts have not run on one since the fix. A server set up before that date should be rebuilt if its `bots` user may have run hostile code.

To report a problem, use GitHub's private vulnerability reporting (the repository's **Security** tab, **Report a vulnerability**). Do not open a public issue for it. If that button is missing, open an issue that asks for a private channel and holds no details.
