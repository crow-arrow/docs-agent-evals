# Configuration

Lanternfish reads `/etc/lanternfish/config.yaml`. After a change, run `lanternfish reload`. A restart is needed only when you change `listen` or `data_dir`.

## Server settings

| Setting | Default | Meaning |
|---|---|---|
| `listen` | `127.0.0.1:8480` | Address and port of the page |
| `data_dir` | `/var/lib/lanternfish` | Folder of the database |
| `public` | `true` | Whether visitors see the page without signing in |

## Checks

```yaml
checks:
  - name: Shop
    kind: http
    target: https://shop.example.com/health
    interval: 30s
    timeout: 5s
```

The shortest `interval` is 10 seconds. The default `timeout` is 10 seconds.

## Behind a reverse proxy

Set `trusted_proxies` to the address of the proxy. Without it, the login limit counts all visitors as one, because every request seems to come from the proxy.
