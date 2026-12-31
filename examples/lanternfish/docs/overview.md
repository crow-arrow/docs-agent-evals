# Lanternfish

Lanternfish is a small status page server. It checks your websites and services from one machine, shows their state on a public page and sends an alert when one of them stops answering.

## What it checks

A check is one of three kinds:

- `http`: requests a URL and expects a status code from 200 to 399.
- `tcp`: opens a connection to a host and a port.
- `ping`: sends an ICMP echo request. This kind needs the `CAP_NET_RAW` capability.

Each check runs every 60 seconds unless its configuration says otherwise.

## When a service counts as down

One failed check is not an outage. A service changes to "down" after three failed checks in a row, and back to "up" after the first check that succeeds.

## Data

Lanternfish keeps everything in one SQLite file, `/var/lib/lanternfish/data.db`. Single measurements are kept for 30 days. Daily averages are kept for two years.
