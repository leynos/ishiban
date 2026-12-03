# Publish the status feed

This guide shows how to upload the static status feed written by
`ishiban export` to a private Scaleway Object Storage bucket, and how a remote
reader interprets it. [ADR 0011](adrs/adr-0011-static-status-feed-export.md)
records why exporting and uploading are separate steps.

The feed contains private session titles, repository names and pull-request
titles. Keep the bucket private. Do not enable Scaleway's bucket website
feature for it: that feature serves objects publicly.[^1]

## Prerequisites

- A running `ishiban collect` on the publishing machine, as described in the
  [users' guide](users-guide.md#run-the-observatory).
- A Scaleway Object Storage bucket with no public access.
- Two Scaleway Identity and Access Management (IAM) applications with API
  keys: a publisher, used only on the publishing machine, and a reader, used by
  the remote consumer. Each needs an IAM policy that permits Object Storage
  access in the bucket's project.
- The AWS command-line interface (CLI) version 2 on the publishing machine.
  Any S3-compatible client works; the examples use `aws`.

## Restrict the bucket to the feed objects

Apply a bucket policy that lets the publisher write only the two feed objects
and lets the reader fetch only those objects. Under policy version
`2023-04-17`, every action that the policy does not allow is denied, so include
the owner explicitly to keep administrative access.[^2]

```json
{
  "Version": "2023-04-17",
  "Id": "ishiban-status-feed",
  "Statement": [
    {
      "Sid": "PublisherWritesFeed",
      "Effect": "Allow",
      "Principal": { "SCW": "application_id:<PUBLISHER_APPLICATION_ID>" },
      "Action": "s3:PutObject",
      "Resource": ["<BUCKET_NAME>/latest.json", "<BUCKET_NAME>/index.html"]
    },
    {
      "Sid": "ReaderFetchesFeed",
      "Effect": "Allow",
      "Principal": { "SCW": "application_id:<READER_APPLICATION_ID>" },
      "Action": "s3:GetObject",
      "Resource": ["<BUCKET_NAME>/latest.json", "<BUCKET_NAME>/index.html"]
    },
    {
      "Sid": "OwnerAdministers",
      "Effect": "Allow",
      "Principal": { "SCW": "user_id:<OWNER_USER_ID>" },
      "Action": "s3:*",
      "Resource": ["<BUCKET_NAME>", "<BUCKET_NAME>/*"]
    }
  ]
}
```

Check the statement syntax against Scaleway's current bucket policy reference
before applying it; this repository does not test it against a live bucket.

## Export on a timer

Create a user service and timer on the publishing machine. Adjust the checkout
path and the `uv` location to match the installation. The service runs in the
checkout, so it reads the same `.ishiban/` state directory as the collector.

`~/.config/systemd/user/ishiban-export.service`:

```ini
[Unit]
Description=Export the Ishiban status feed

[Service]
Type=oneshot
WorkingDirectory=%h/ishiban
ExecStart=%h/.local/bin/uv run ishiban export --html
```

`~/.config/systemd/user/ishiban-export.timer`:

```ini
[Unit]
Description=Export the Ishiban status feed every five minutes

[Timer]
OnBootSec=2min
OnUnitActiveSec=5min

[Install]
WantedBy=timers.target
```

The export succeeds even when the collector has stopped: the feed then reports
`stale` evidence, which is the signal the reader needs.

## Upload on a separate timer

Store the publisher's credentials in a file that only the service account can
read, for example `~/.config/ishiban/publish.env` with mode `0600`:

```ini
AWS_ACCESS_KEY_ID=<PUBLISHER_ACCESS_KEY>
AWS_SECRET_ACCESS_KEY=<PUBLISHER_SECRET_KEY>
AWS_DEFAULT_REGION=fr-par
AWS_ENDPOINT_URL=https://s3.fr-par.scw.cloud
ISHIBAN_BUCKET=<BUCKET_NAME>
```

`~/.config/systemd/user/ishiban-publish.service`:

```ini
[Unit]
Description=Upload the Ishiban status feed
After=ishiban-export.service

[Service]
Type=oneshot
EnvironmentFile=%h/.config/ishiban/publish.env
WorkingDirectory=%h/ishiban/.ishiban/export
ExecStart=/usr/bin/aws s3 cp index.html s3://${ISHIBAN_BUCKET}/index.html \
    --content-type text/html --cache-control no-store
ExecStart=/usr/bin/aws s3 cp latest.json s3://${ISHIBAN_BUCKET}/latest.json \
    --content-type application/json --cache-control no-store
```

`~/.config/systemd/user/ishiban-publish.timer`:

```ini
[Unit]
Description=Upload the Ishiban status feed every five minutes

[Timer]
OnBootSec=3min
OnUnitActiveSec=5min

[Install]
WantedBy=timers.target
```

Enable both timers, and allow them to run without an interactive login:

```bash
systemctl --user daemon-reload
systemctl --user enable --now ishiban-export.timer ishiban-publish.timer
loginctl enable-linger "$USER"
```

Omit the `index.html` upload line, and `--html` from the export service, to
publish JSON only. If the bucket rejects uploads from a recent AWS CLI with a
checksum error, add `AWS_REQUEST_CHECKSUM_CALCULATION=when_required` to the
environment file.

An upload failure leaves the previous objects in place. Their `exportedAt`
value ages, so the reader sees the outage without any further signalling.

## Read the feed

For a one-off check, create a short-lived presigned link with credentials that
may read the object, then fetch it from any machine:

```bash
aws s3 presign "s3://<BUCKET_NAME>/latest.json" --expires-in 900
```

For unattended checks, give the consumer the reader application's API key and
fetch the object with an authenticated request:

```bash
aws s3 cp "s3://<BUCKET_NAME>/latest.json" -
```

## Interpret the feed

`latest.json` is one complete document. Read it in this order:

1. Compare `exportedAt` with the current time. If it is older than
   `evidence.staleAfterSeconds`, the exporter or uploader has stopped, and
   nothing else in the document is current.
2. Read `evidence.status` and `evidence.reason`.
3. Read `sessions` only as last-known facts when the status is not `current`.

| `evidence.status` | Meaning                                                              |
| ----------------- | -------------------------------------------------------------------- |
| `current`         | The collector is attached to Lody and wrote to its journal recently. |
| `degraded`        | The collector is attached, but reports the warning in `reason`.      |
| `stale`           | The collector is stopped, disconnected or has gone silent.           |
| `unavailable`     | The journal holds no readable write.                                 |

_Table 1: Evidence statuses in the exported feed._

`evidence.lastObservationAt` is the last time the Lody observer delivered an
event. It can be old while every agent is idle, so it does not decide the
status. `evidence.lastJournalWriteAt` is the collector's last journal write,
which advances at least every five minutes while it follows Lody.

Each entry in `sessions` carries:

- `title`, `link`, `repoFullName`, `branchName` and `parentSessionId`;
- `state`, the agent activity, and `freshness`, the session's own evidence
  freshness;
- `stage` and `stageReason`, the pull-request workflow stage, with
  `pullRequests`;
- `lastProgressAt`, the last observed runtime evidence, or `null`;
- `blocker`, which is `null`, `waiting`, or `turn_failed` with a one-line
  summary.

Activity and workflow stage are independent. A `waiting` blocker means the
agent is waiting; it does not mean a workflow dependency is blocked. `counts`
reports how many archived and removed sessions were omitted.

[^1]: Scaleway, "How to use bucket website",
    <https://www.scaleway.com/en/docs/object-storage/how-to/use-bucket-website/>.

[^2]: Scaleway, "Bucket policies overview",
    <https://www.scaleway.com/en/docs/object-storage/api-cli/bucket-policy/>.
