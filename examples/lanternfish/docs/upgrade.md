# Upgrades and backups

## Upgrade

Install the new package or start the new image. The database is changed on the first start, and this cannot be undone. Make a backup first.

Version 1 cannot be upgraded to 2.4 directly. Upgrade to 2.0 first, start it once, and then go on to 2.4.

## Backup

```bash
lanternfish backup /srv/backup/lanternfish.db
```

The command works while the server is running. Do not copy `data.db` by hand while the server is running: the copy can be damaged.

The backup does not contain `config.yaml`. Save that file yourself.

## Restore

1. Stop the server.
2. Copy the backup to `/var/lib/lanternfish/data.db`.
3. Start the server.

A backup can be restored only with the same version or a newer one.
