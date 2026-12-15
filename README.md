# tekmarshark

A local FastAPI/WebSocket instrument console for tekmar tN4 networks. Run it on the
machine connected to the gateway. Browsers share one gateway connection.

## Run

Python 3.12 or newer and uv are required. From this checkout:

```sh
uv run --frozen tekmar-tn4-dashboard --tcp 192.0.2.10:3001
uv run --frozen --extra serial tekmar-tn4-dashboard --serial /dev/ttyUSB0
```

The default browser address is `http://127.0.0.1:8482`. Use
`--host 0.0.0.0` to listen on the LAN, and open the server's LAN address.
TCP requires a transparent serial bridge set to the same baud rate as
`--baudrate`; the 482 itself has an RS-232 port. No external packet service
is needed. Direct serial uses 187500 baud by default with custom firmware;
stock firmware and TCP bridges default to 9600. Use `--baudrate` to override
either default. The custom firmware is the default. Use `--vendor` to monitor
stock tRPC without native tracing or gateway error counters.

Custom images support both 482 hardware profiles and the 485 carrier. A 485
has four field buses (0 through 3); the dashboard uses the advertised ports
for traces, diagnostics and controls. In Normal mode the 485 accepts its
original native UART packets alongside tRPC. For bus traffic, the dashboard
records only the dedicated per-port RX and TX trace, not the 485 compatibility
copies or host submissions. A submission rejection is still a host event.
Identical payloads on different ports, and repeated transmissions on one port,
remain separate observations. Raw mode still captures its native frames.

On a 485 the network monitor also shows the three local alert inputs,
separate from the field buses. Normal mode reads them once on connection
and then follows change and refresh reports; no bus scan or polling is
needed. **Alert** and **Clear** include the physical Make/Break switch
setting. No reading, a lost connection or Raw mode is never shown as clear.

On every connection the dashboard checks the build bundled with the Python
client. It leaves a matching gateway alone, updates an older custom build,
and provisions a positively identified bootloader with a matching board
identity. A shared LPC2146 chip ID alone does not select an image. Stock 482
firmware cannot request that handoff: the dashboard displays the
[official Test-button procedure](https://www.watts.com/our-story/brands/tekmar/482firmware)
and retries automatically. With `--vendor` it can monitor stock tRPC until
the operator puts the gateway into update mode. A source checkout without a
bundled image can monitor but cannot flash.

For a dashboard checkout using the Git dependency, install a firmware-bearing
client sdist into the dashboard environment, then run the installed command
directly so a project sync does not replace it with an image-less Git wheel:

```sh
uv sync --frozen --extra serial
uv pip install --no-deps --reinstall /path/to/tekmar_tn4-0.1.0.tar.gz
.venv/bin/tekmar-tn4-dashboard --serial /dev/ttyUSB0
```

## Compatibility clients

The dashboard can also replace the packet server for the
[WillCodeForCats integration](https://github.com/WillCodeForCats/tekmar-482).
Enable the separate TCP listener explicitly:

```sh
uv run --extra serial tekmar-tn4-dashboard --serial /dev/ttyUSB0 --host 0.0.0.0 --compat-port 3000
```

Point the integration's packet-server host and port at this machine and port
3000. The HTTP port is not the packet-server port. The listener inherits
`--host`; use `--compat-host` to bind it to a different interface.
It has no authentication, including when a web operator key is configured.
Enable it only for trusted clients: their stock updates can change real
device settings. The upstream 0.9.34 integration also sends a periodic
DateTime update; a passive test installation must suppress its timekeeper.

In Normal mode, every peer sees the gateway's original supported tRPC replies
and reports, including replies caused by other clients. Once a device type is
known the listener passes only the methods the upstream device class handles.
For example, thermostat temperatures and setback events pass unchanged, but
snow control setback events stay in the gateway trace; forwarding even an
unavailable value to that class can terminate the upstream receive loop.
Supported requests and updates are forwarded, not answered from a cache.
ReportingState and SetbackEnable are shared gateway settings. A stop that
conflicts with a known client request is filtered without closing the
connection or fabricating a reply. Native frames, custom
methods and diagnostic packets remain available to the dashboard only.
Entering Raw mode, losing the gateway or running an exclusive operation
disconnects these clients; no buffered command is replayed on reconnect.
The **Clients** tab separates gateway sessions from compatibility connections.
Under **Gateway clients**, each cooperating Normal-mode application announces
its role, tekmar-tn4 package version and a random per-connection ID. The
gateway relays these announcements even when clients cannot see each other's
requests. A clean departure removes the row; silent sessions expire after
90 seconds. A missing row does not prove the link is exclusive.

**MCU enabled** shows which Normal streams are actually on. **Clients
request** combines this dashboard's needs with recent peer announcements.
The MCU stores no per-client subscriptions. Numbers after Trace and Errors
are bus numbers; GW means gateway errors. Advertising a need neither starts
the stream nor stops it on release. The dashboard requests stock inventory
reporting without overriding the gateway's reporting switch.

Cooperating clients ask peers before disabling streams, but a missed reply
or simultaneous change can still interfere. This is not a lock. The passive
MCP `network_status` exposes the latest selection, requests and roster
without sending a request.

Use one designated updater. On a coordinated firmware handoff, tekmarshark
stops sending and waits for the updater's verified completion or five full
minutes without ISP traffic. Every fragment of an ISP reply extends the wait.
It reconnects to refresh state, not to overwrite a different build or take
over an abandoned ROM session. The tRPC trace identifies grants, busy replies
and completion by update ID. Older gateways and manual ROM entry require
exclusive access to the UART.

While another updater owns the UART, the dashboard refuses exclusive
operations. A manual install keeps the connection until programming finishes
even if the browser disconnects. Individual ROM exchanges still have
timeouts, but there is no five-minute limit on the transfer.

**Compatibility clients** shows the listener, active peers, directional counts,
filtered input, recent activity and the last 16 disconnects.
Select a connection for its own bounded, directional tHA history. The
decoder is the same one used for the gateway's tRPC trace; TCP hex records
do not have the UART framing or checksum. A compatible reply is a candidate,
not an acknowledgement of a particular client action. Unsolicited reports
and replies shared by other clients are shown as such.

## Wiring

Open **Wiring** (`/#wiring`) to see one line per gateway tN4 pair,
reported sources and, on the 485, the three local alert inputs. Select a
bus to isolate it. Open a source for its existing device or peer details.
Download produces a standalone SVG of the selected view, including addresses,
current readings and the export time. Treat it as private site data.

In Normal mode **Primary paths** uses the MCU's presence directory. **All RX
paths** adds dashed taps on other confirmed receive buses. These are copies
of a logical address, not additional thermostats. Control paths identify
addresses, not individual boxes: one reset control can announce both boiler
and mixing loops. Loop labels apply only to the reporting source's own subnet.
Without a presence directory, trace sources stay separate. A stock inventory
can identify a tHA address without supplying a tN4 node.

The [402 controller drawing, p. 11](https://www.watts.com/dfsmedia/0533dbba17714b1ab581ab07a4cbb521/42871-source/638820695660000000/402-d-06.pdf#page=11)
labels the upper pair **Mix Exp.** and the lower **Boil Exp.** Wiring draws
one inferred housing when matching 402 masters announce the same unopposed
boiler and mixing loops and both are received on each other's primary bus.
Each port still opens its own address. Hover for the gateway terminal
numbers. Extra RX paths appear on the socket, not as additional cables.

Monitor uses the same evidence for a single controller card. Select
**Boiler** or **Mix 1** to inspect that loop's own reports and settings.
Block labels compare the exact reported payload at the same block and
instance on the other loop. Equal bytes are not proof of a shared setting.
Confirmed receive-only copies remain in the trace and source list, not
as controls. MCP `list_devices` returns the primary loops separately with
`controller_paths`; use `include_rx_paths` to include alternate sources.

This is a passive network schematic, not an installation drawing. Tap order
and colors are diagram conventions. No mapped paths does not mean disconnected.
The bus cannot identify cable routing, passive wiring centers or individual
end-device terminals. Gateway terminal references:
[482 manual, p. 4](https://www.watts.com/dfsmedia/0533dbba17714b1ab581ab07a4cbb521/42923-source/638820695670000000/482-d-09.pdf#page=4)
and [485 manual, p. 8](https://www.watts.com/dfsmedia/0533dbba17714b1ab581ab07a4cbb521/42928-source/638820695670000000/485-d-03.pdf#page=8).

## Monitor

Normal mode displays inventory, reported settings, native traffic in both
directions and tRPC traffic. All available diagnostic sources and Normal
trace ports are selected by default. Raw mode defaults to passive capture
without link acknowledgments. A native source address is not, on its own,
a confirmed physical device or model. In Normal mode, capable firmware
can request a source's product identity without changing its settings.
When an address moves or identifies as a different device, its previous
settings and register values are removed from the current peer details.
Earlier frames remain available in trace history.

On reconnect the dashboard rebuilds identified devices from the gateway's
block and operating directories. A device can have readings before its
first live frame. This adds no traffic or last-seen time. In peer details,
`cached_state` identifies this view; the trace and received message counts
remain session-local. Suspect samples stay visible in diagnostics but do not
supply current readings. Settings still require matching live reports.

The dashboard checks the gateway's capture configuration every 15 seconds.
If a gateway restarts without disconnecting its serial adapter, the dashboard
reconnects and restores its selected trace and error subscriptions. These
checks read the gateway itself; an idle field bus does not trigger a reconnect.
On both serial and TCP the dashboard adds its requested sources to the
gateway's existing selection. Extra sources from other clients do not trigger
a reconnect. Disconnecting leaves the shared subscriptions in place.

**Diagnostics > Shared device SRAM** shows how much space remains for
inventory, device presence, route counters, configuration blocks and
operating samples combined. **Operating cache** counts samples by report
family. Evictions count older samples displaced by memory pressure;
misses count incoming samples the gateway could not retain. Neither is a
frame log drop. MCP `network_status` exposes both counters and the total
pool size in bytes under `gateway.status_cache`.

Mixed and Trace use separate tN4, tRPC and Gateway tabs with independent
scroll positions. RX and TX are relative to the gateway on the selected link.
Extended Raw labels the gateway's own on-bus echo as TX. It is not a
device reply and cannot create a peer or update its settings.
Click an endpoint or use **End device** to filter by a source or explicit
destination. A bus-wide broadcast is not attributed to individual devices.
**Show in trace** opens the appropriate protocol tab with just that device
selected. **Clear filters** restores the unfiltered display; neither action
changes what is recorded.

Open a thermostat card or use **Operations → Device controls** to adjust its
target or mode in the same device dialog. Controls appear only when supported.
Canceling a review returns to the draft without sending it.
**Gateway readings** shows measured room and floor temperatures, their current
targets when available, humidity, demand and the active setback period.
**Device info** holds advertised capabilities, metadata and raw values.
Native block rows keep their gateway settings labeled separately from decoded
bytes. The sliders icon focuses the same control used in the header.

**Device pages** maps documented front-panel menus to received tN4 blocks on
the 402, 530, 532, 545, 553 and 654. Each section links to the corresponding
page in the manufacturer's manual. A block reference opens the byte diagram
for that route. Stored periods are shown separately; they are not the active
setpoint. These are selected mappings, not a replica of every menu or a claim
that an optional setting is enabled. Opening this view performs no bus I/O.

On a custom gateway in Normal mode, use the sliders icon beside a reported
thermostat value to edit it. Review shows the route, period, and old and new
values before you confirm. A target edit changes just that stored period;
it does not switch the active schedule. Mode, heat, cool, floor, fan and
humidity controls appear only where supported. On the 553, you can also
change the heating schedule assignment; event count and cycle are editable
only on the schedule owner. Sensor assignments, readings and incomplete or
unanswered blocks stay read-only here. The dashboard checks the live
identity and block before writing and reports the device's readback, not
just a link acknowledgment.

Open **Configuration** in a device dialog and use **Settings** to edit by
name and unit, including on devices without a front-panel guide. On a
654, **Additional melt time** is the time to continue melting after the
sensor dries, not the slab target or the manual melt duration. Select a
value and review the device, route and old and new values before applying.
A missing editor means that a write has not been verified for the observed
device and configuration; it does not mean the device lacks the setting.
See [device configuration coverage](docs/device-configuration.md) for the
supported families and model-specific limits.

Gray rows are model-specific read candidates, not confirmed features. **Not yet
queried** means no report or completed dashboard read on this connection;
**No reply** means a dashboard read completed without a report. A thermostat
with no observed route can show model candidates, but cannot refresh them.
Each actual report, including an empty one, shows the received payload. Indexed
instances stay separate. The heading shows the block ID once; hover it for the
received ID bytes. The colored fields start at the support mask. Unmapped bytes
are amber; the trace inspector still shows the full frame.

Opening the dialog is passive. On a custom gateway in Normal mode, **Refresh
blocks** immediately reads the route's identity, model candidates and previously
observed blocks without confirmation while tracing continues. The progress
bar counts completed reads, not elapsed time. An empty mask is a reply; a
missing reply leaves the last sample visible and marked as such.
When serving the UI under a DNS alias, set `--operator-host NAME` (or
`TEKMAR_OPERATOR_HOST`) to that exact hostname to allow same-origin actions.

Opening **Traffic** or **Diagnostics** reads the gateway's traffic counters
and refreshes them while visible. Each counter runs without a host and stops
at 4,294,967,295 (shown with a trailing +). Bus totals include invalid RX and
unattributed TX and run from gateway boot. Physical routes count valid RX and
single-destination TX by link outcome while tracked. Retiring a peer clears
its routes and device state, not the bus totals or recorded frames.

The tN4 trace gives the payload the most space. The bus byte is shown once
beside RX/TX. Under the end device, four header octets summarize priority,
message ID, source subnet, and source node with payload length. Open a frame
for the full wire-order diagram with escaped bytes, offsets and bit ranges.
Green marks decoded data;
amber hatching marks the specific unresolved bits or bytes. Red means invalid
data, not a correctly decoded device fault, which gets a separate notice.
Documented padding stays visible even when nonzero. A clock report can be
fully decoded and still show a notice that its weekday disagrees with its date.
Known payload flags show their meaning alongside the bit position and binary
value, including thermostat demand, supported slots and active schedule.
Scroll into history to hold your place while capture continues, or select
**Jump to newest** to return to the top. Pausing the monitor freezes its
traffic and device overview; recording, gateway status, alert inputs and the
other workspaces stay live.
Use **Decode status** on the gateway or client trace to isolate decoded,
partial, invalid, or informational records. It combines
with the other display filters and never changes what is captured.
Host wire bytes are reconstructed from accepted TPCK frames; they are
not a byte-for-byte recording of malformed UART traffic.

## Agent diagnostics

Connect an MCP client using [Streamable HTTP](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports#streamable-http) at
`http://127.0.0.1:8482/mcp` (or the same LAN address and port you use for
the dashboard). No second server or gateway connection is needed. The tools
read cached observations; they cannot send frames, run discovery, change
settings, or update firmware.

| Tool | Use |
| --- | --- |
| `network_status` | Check gateway mode, connection, capture settings and retained trace coverage. |
| `wiring_diagram` | Read the same map as Wiring: terminal pairs, primary and alternate receive buses, inferred controller groups, expansion ports and local alert inputs. |
| `bus_timeline` | Compare per-port RX, TX outcomes, invalid frames and capture loss across a time window. |
| `trace_search` | Filter and page through tN4, tRPC and diagnostic records by time, port, device, or message. |
| `trace_frame` | Retrieve one record's decoded fields, endpoints and hex. Request the wire diagram separately for recent frames. |
| `list_devices` / `device_state` | Inspect observed sources, cached readings, identities and reported configuration. |
| `device_presence` | List last confirmed peer RX, known model, confirmed receive buses and earlier recorded addresses without polling devices. The same directory is under Diagnostics. |
| `operating_status` | Page through cached operating samples by MCU slot, optionally filtering by device key. I/O values may include the retained discovery label. |
| `gateway_errors` | Read cached 32-bit firmware error totals, distinct from observed event counts. |
| `archive_summary` | Check storage usage, retained times and IDs, and original verdict counts without replaying frames. |
| `archive_search` | Find durable frame IDs by capture time, port, layer, native message or original verdict. |
| `archive_frame` | Inspect one archived frame's raw bytes and compare the original fields to a fresh decode. |
| `archive_coverage` | Replay a fixed range with the installed parser. Returns verdict counts, transitions and example frame IDs. |
| `viewfinder_pin` | Present an archived frame to the user with a plain-text note and optional highlighted wire byte. Returns a shareable dashboard path. |
| `viewfinder_pins` / `viewfinder_frame` | List annotated pins, then inspect a saved copy even after its original frame expires. |
| `viewfinder_unpin` | Remove one shared note and pinned copy without changing the capture. |

Start with `network_status`. Use `bus_timeline` to locate a spike. To zoom into
an older interval, narrow `minutes` and set `end_at`. Pass the bucket's
`start_at` and `end_at` to `trace_search` and inspect individual sequence
numbers with `trace_frame`. Search pages omit hex by default;
`next_before_seq` goes backward and `next_after_seq` continues forward.
Times are Unix seconds unless labeled `gateway_ms` (firmware uptime).

The trace ring holds up to **30 minutes or 50,000 compact records**, whichever
fills first. Minute summaries cover **six hours** independently of the trace
ring. Both live only in memory and start empty after a service restart.
Check the returned coverage and gap counts before interpreting silence.
Capture loss and history eviction are reported separately.

MCP is enabled by default. Use `--no-mcp` to disable the endpoint or
`--mcp-key-file PATH` to require a separate diagnostics bearer key. Clients
send that key via `Authorization: Bearer <key>`; it does not grant operator
access. Agents connected to `/mcp` can edit shared pins, not device settings.
Notes and pinned frames are visible to dashboard viewers. Use any hostname or IP address that reaches the dashboard, including
a VPN alias. MCP does not resolve or allowlist hostnames. When a client
sends an Origin, it must match the requested scheme, host and port. Keep
this service on a trusted network or configure a diagnostics key.

### Agent configuration

To let an agent change end-device settings, run the live custom dashboard
with `--operator-mcp-key-file PATH` (or set `TEKMAR_OPERATOR_MCP_KEY_FILE`).
The dashboard creates a private key file if absent. Use a separate key from
diagnostics. Connect a second Streamable HTTP MCP client to `/mcp/operator`
on the dashboard port using that key as a bearer token. Use a trusted local
connection, VPN or HTTPS; do not send bearer credentials over an untrusted
unencrypted link. The browser stays unlocked by default and `/mcp` stays
passive. Replay-only dashboards do not expose the operator server.

1. Call `configuration_devices` and select the intended physical route.
2. Call `device_settings` for that route. Use an exact setting ID for a full
   choice list. Copy its owner and baseline; do not construct wire values.
   If reports are missing or stale, explicitly call `refresh_device_settings`
   to request the known blocks from that device, then inspect the result again.
3. Call `preview_setting`. It only creates a temporary review. Show the
   device, route and old and new labeled values to the operator.
4. After explicit approval, call `apply_setting` once with that ticket and
   `confirmed=true`. Success requires device readback. If the device changes,
   a ticket expires, or the result is uncertain, inspect again. Do not retry a
   write automatically. These tools do not offer raw frames, gateway mode
   changes, equipment start commands or firmware updates. Changing a setpoint
   or operating mode can still cause the equipment to call for heat or cooling.

## Record and replay

Add `--frame-log FILE` to the dashboard command to keep a private SQLite
archive. It records both directions of the gateway trace, including invalid
tN4 captures, regardless of browser connections, display filters or pauses.
Per-client TCP traffic has a separate in-memory history. Recording is off
unless configured; it does not recover traffic from before it was enabled.

```bash
tekmar-tn4-dashboard --serial /dev/ttyUSB0 --frame-log captures/frames.sqlite3
```

The archive keeps **256 MiB** by default, with no age or record-count cutoff.
Set `--frame-log-mib 1024` for 1 GiB. The budget includes SQLite tables and
indexes; leave extra disk space for the write-ahead log and shared memory.
Recording prunes the oldest archive IDs first, including on startup if you
lower the limit. Use `--frame-log-records N` only for an additional count cap.
Neither limit affects read-only replay or the separate live trace ring.

Diagnostics shows archive usage. MCP `archive_summary` reports the committed
size, retained time span, IDs, gap markers and counts by capture-time verdict.
Use `archive_frame` on `first_gap_id` or `last_gap_id` to inspect a gap. The archive
uses [SQLite full auto-vacuum](https://www.sqlite.org/pragma.html#pragma_auto_vacuum)
so pruning releases whole unused pages. An existing tekmarshark log without
auto-vacuum is rebuilt once when opened for recording; allow temporary disk
space for that rebuild. Read-only replay never converts a file.
The recorder batches writes on one `aiosqlite` connection. Archive queries use
separate read-only connections, so replay never shares a write transaction.
Check `network_status.frame_log`
for queue depth, write failures and drops this run. Gateway, host and recorder
gaps remain distinguishable. A recorder gap appears in capture order at the
first lost frame, with its capture time, run-local `first_seq`, and count.
A sudden process or power loss can lose the
uncommitted batch. Captures contain device traffic: keep them private.

### Testing whether status changes are announced

The device dialog and MCP `operating_status` show the MCU's **last observed**
operating values. These are separate from live traffic. To test whether
snowmelt changes were announced, use the archived **tN4 TX** record IDs for
two identical read-only status queries, the last matching reply's archive ID,
and the exact source key of the replies:

```sh
uv run python tools/audit_announcements.py frames.sqlite3 FIRST_TX SECOND_TX LAST_RX PORT:SS:NN
```

The tool opens the archive read-only. It checks the same run, port, source,
role and keys, including split replies, and refuses ambiguous intervals. It
distinguishes an unprompted change from a difference first found on readback
and from a key that did not change. A difference can also be a change during
the read; an unchanged endpoint cannot rule out a missed transient.

To check every recorded status service in a bounded interval, use:

```sh
uv run python -m tools.audit_status_sweep frames.sqlite3 --first FIRST_ID --last LAST_ID
```

Omit the bounds to use the currently retained interval. The audit matches
completed Normal reads on the same physical line to peer reports, including
both I/O change and discovery values. It counts comparable **fields**, not
devices, and separates clock progression from equipment changes. Examples
include the prior observation, request and reply archive IDs. Sessions,
capture gaps and invalid frames break comparisons. No compatible reply or
no changing field means the test is inconclusive for that service.

### Viewfinder

Open **Viewfinder → History** to browse newest-first by layer, captured decode
status, bus, or local date/time. It opens on **tN4 bus** when bus observations
exist, otherwise **All layers**. Select **tRPC** for host requests and replies.
Older 485 host envelopes remain inspectable under **Host** or **All layers**;
no archive or pin is rewritten. Pages stay at a fixed capture watermark until
you refresh or change a filter. Select a row to inspect its original wire bytes
with the current decoder. Capture gaps are records, not invalid packets.

To show a finding to someone, call `archive_search`, then `viewfinder_pin`
with the returned `archive_id`, the record's `id` as `frame_id`, and a
`note`. Optionally set `wire_offset` to a zero-based byte in
`captured.wire_hex`, **including** framing and escapes. The returned `url` is
relative to the dashboard and opens the annotated diagram directly.
**Viewfinder → Pinned frames** updates when an agent adds, edits or removes a pin.

Pins are private presentation copies, kept separately under
`$XDG_STATE_HOME/tekmarshark/pins` (default: `~/.local/state/tekmarshark/pins`).
Up to 64 frames per archive survive restarts and capture eviction. Pin again
to replace a note or highlight. Unpinning deletes only the presentation copy.
Offline browsing and pinning never modify the source capture.

For a repeatable parser test:

1. Call `archive_summary`; save the `archive_id`, `oldest_id` and `through_id`.
2. Call `archive_coverage` with `after_id = oldest_id - 1` and that fixed
   `through_id`. Follow `next_after_id` with the same filters; add the page
   counts. Inspect examples with `archive_frame`. Run an unfiltered pass as
   well as a partial-only pass to catch regressions in previously decoded frames.
3. Run the same range after a parser change. A different archive ID or a
   truncated range is not the same corpus. To freeze the data before retention
   removes it, use SQLite's online backup, not a copy of an open database.

```bash
sqlite3 captures/frames.sqlite3 ".backup 'captures/corpus.sqlite3'"
tekmar-tn4-dashboard --frame-log captures/corpus.sqlite3 --port 8483
```

The same web dashboard and `/mcp` are available with or without a live gateway.
Omit both `--serial` and `--tcp` to open the existing log read-only. No serial
port, gateway connection or device controls are enabled. With an endpoint,
MCP can replay committed frames while capture continues. Both paths use the
same packet renderer. A valid device fault stays decoded; a physical CRC failure
stays invalid. A parser exception is counted separately as `decoder_error`.

## Controls and privacy

Monitoring reads inventory and configuration; it does not set connected
device parameters. A failed scan retries with capped backoff; a successful
scan waits for topology changes. A thermostat address move retires controls
at both addresses until rediscovery. Setting confirmations are bound to the
discovered owner, so reopen an old form after a move or reconnect.
Review and confirm a control operation before it is sent. In Normal mode,
inspections and device controls use the open connection without interrupting
recording or disconnecting compatibility clients. Discovery, dumps and water
reads follow the existing trace; enable the requested ports in monitoring
first. Firmware updates, Raw diagnostics and explicit mode changes still
need exclusive access. Raw frames,
register edits and schedules use value pickers instead of text commands.
Raw payload length is calculated from the selected bytes. Firmware updates
require a client installed from a firmware-bearing source
distribution; a client wheel built directly from Git has no image.

Controls are unlocked by default. Use only on a trusted LAN; do not
forward this service to the internet. `--key-file PATH` optionally gates
commands with a private operator key; it does **not** hide telemetry.
Data lives in bounded memory unless a browser exports it. Keep keys,
exports and deployment configuration outside Git.

## Development

```sh
uv sync --frozen
uv run python -m unittest
uv run pre-commit run --all-files
```

Tests use synthetic packets and a documentation-only endpoint. Icons are
vendored from Lucide; see the included icon license.
