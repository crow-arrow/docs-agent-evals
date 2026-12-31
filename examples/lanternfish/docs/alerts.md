# Alerts

Lanternfish sends one message when a service goes down and one when it is up again. It does not repeat the message while the service stays down.

## Channels

- Email, through your own SMTP server.
- Webhook: a `POST` request with a JSON body to a URL of your choice.
- Matrix, from version 2.3.

SMS is not supported.

## Failed deliveries

A webhook that does not answer with a 2xx code is tried again after 1, 5 and 25 minutes. After that, the message is dropped and written to the log. Emails are not tried again by Lanternfish, because the SMTP server does that.

## Quiet hours

`quiet_hours` holds messages back and sends them together when the quiet time ends. It works for email only. Webhook and Matrix messages are always sent at once.
