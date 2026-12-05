# Device configuration coverage

A front-panel setting, a readable tN4 field and a verified edit are different
things. The table below distinguishes a manufacturer-defined write format
from a change confirmed by device readback. Neither is a promise about
another model, revision or installation.

In the device dialog, open **Configuration** and use **Settings**. Select a
reported setting, review the device and old/new values, then apply. A setting on another
physical route is not evidence that this route accepts the same change.

| Device or function | Settings shown when confirmed |
| --- | --- |
| Thermostat | Available operating modes and stored heat, cool, floor, fan and humidity values by period. Equipment, supported slots and the reported limits determine which choices appear. |
| Snow melting | Melt, idle and storm slab targets, stored run times and supported scene/schedule choices. Changing a stored target or time is not a start command. |
| 161/162 setpoint control | Targets for the reported application (such as DHW, floor, spa or pool) and period, subject to that application's maximum. |
| Schedule owners and members | Schedule assignment where supported; on an owner, the supported event count, repeat cycle and reported event times. A member does not gain a second copy of its owner's weekly table. |
| Plant controllers and other devices | Only settings with a verified writer on the identified model. Boiler temperatures, relay states, counters and faults are not adjustable setpoints. |

The block and instrument views remain available when there are no editors.
Use **Refresh blocks** to request missing reports. A partial refresh keeps
the answers received and identifies requests the gateway could not finish;
**No reply** is reserved for completed requests that drew no response.
Refreshing cannot make a hardware switch or an unverified field writable.

## Display units

These six models have a software setting for Fahrenheit or Celsius. It
changes the device's display, not the encoding of temperatures on the bus.

| Model | Manufacturer's menu |
| --- | --- |
| 402 | [Adjust, p. 18][402-adjust], User or Installer |
| 530 | [Adjust, p. 8][530-units], available to the user |
| 532 | [Programmable settings, p. 15][532-units], locked or unlocked |
| 545 | [Misc, p. 22][545-units], User, Installer or Advanced |
| 553 | [Display, p. 16][553-units], User or Installer |
| 654 | [Display, p. 17][654-display], User or Installer |

The 483 model tables identify the units field; the 486 defines and can send
the six-byte preferences record (`0x14`). Only its second byte changes:
`0` for Fahrenheit, `1` for Celsius. Require an identified model from this
list, a complete six-byte report, support bit `0x02`, and a known current
value. Preserve access, backlight, time format, daylight saving and exercise
bytes exactly, even unsupported placeholders. A short report may suffice to
display the units but not to change them. This is write-format evidence, not
an observed units change on every model.

## Snow Melting Control 654

The [Set Temp menu, p. 14][654-targets] distinguishes stored durations from the
remaining time in the View menu. All three durations apply to PWM, boiler,
mixing and electric operation, not the sensor-only application.

| Setting | tN4 block | Bounded edit and evidence |
| --- | --- | --- |
| Manual Melt Run Time | `0x74` | 30 to 1,440 minutes. The 483 reader and 486 writer agree on one little-endian word. |
| Additional Melt Time | `0x75` | 0 to 360 minutes. Same word layout; an operator-authorized change was confirmed by readback on a 654. Applies with an 090/094 sensor or zone tracking. |
| Storm Run Time | `0x79` | 30 to 1,440 minutes. Same word layout; requires a reported Storm target set to a temperature, not Off. |

Each timer has its own two-byte report (mask `0x03`) and no sibling field.
Changing a duration does not request Melt or Storm. Manual Run is a User or
Installer menu item; Additional and Storm Run are Installer menu items. That
is not a remote write-permission table: the confirmed Additional Melt edit
was accepted at User level.

The [System menu, p. 21][654-system] groups 090 and 094 together but lists 095
separately. The indexed `0x7A` report identifies the sensor slot and a type
byte; the available writer descriptor does not name the byte values. Both
sensor families can detect moisture. Likewise, [Track Zone, p. 24][654-track]
is a local On/Off choice for zones 2 through 12 to follow zone 1. Block
`0xC4` reports a zone ID, not a verified Boolean. Do not infer a sensor part
number from wet/dry status or enable a tracking-only edit from a nonzero ID.

Melt, Idle and Storm temperatures are separate stored targets (`0x71`,
`0x72`, `0x78`); only Idle and Storm allow Off. One more bounded setting
is [Scenes, p. 17][654-display]: None or Away in the four operating
applications. The supported last byte of the eight-byte scene record
(`0x0E`) is a Boolean; preserve the first seven bytes. This does not change
the *Away Key* option or select the Away scene. Do not generalize the toggle:
the [532 uses a switch][532-switch], and the [553 offers four choices][553-scenes].

## What Stays Read-Only

On the 402, the [Adjust menu, pp. 16-18][402-plant] lists boiler and mixing
reset temperatures and warm-weather shutdown thresholds. A reported curve
(`0x02`) or setback slot (`0x0B`) does not by itself identify which loop or
front-panel period an edit would affect. DHW and setpoint exchange blocks
(`0x24`, `0x25`) have field writers, but that does not verify every 402
menu choice. For example, [DHW mode 5, p. 24][402-dhw] needs a sensor at
the boiler outlet and a separate tank aquastat. A supported mode byte is
not evidence of that installation. No blanket 402 plant editor follows.

For other products, use their [device-specific controls][client-devices]
where established; do not inherit controls from a similar-looking device.
For any edit, review the current identity, physical route, block and
instance. A tN4 update has no field mask: use the complete positional
record, change only the reviewed field, then read it back from that peer.
A link acknowledgment is not application confirmation; a timeout is not
permission to repeat the write. See the [addressed-write reference][writes].

[402-adjust]: https://www.watts.com/dfsmedia/0533dbba17714b1ab581ab07a4cbb521/81499-source/638820695310000000/402-d-07.pdf#page=18
[402-plant]: https://www.watts.com/dfsmedia/0533dbba17714b1ab581ab07a4cbb521/81499-source/638820695310000000/402-d-07.pdf#page=16
[402-dhw]: https://www.watts.com/dfsmedia/0533dbba17714b1ab581ab07a4cbb521/81499-source/638820695310000000/402-d-07.pdf#page=24
[530-units]: https://www.watts.com/dfsmedia/0533dbba17714b1ab581ab07a4cbb521/81647-source/530-ul-06.pdf#page=8
[532-switch]: https://www.watts.com/dfsmedia/0533dbba17714b1ab581ab07a4cbb521/42950-source/532-dl-01.pdf#page=9
[532-units]: https://www.watts.com/dfsmedia/0533dbba17714b1ab581ab07a4cbb521/42950-source/532-dl-01.pdf#page=15
[545-units]: https://www.watts.com/dfsmedia/0533dbba17714b1ab581ab07a4cbb521/81708-source/545-d-06.pdf#page=22
[553-units]: https://www.watts.com/dfsmedia/0533dbba17714b1ab581ab07a4cbb521/42964-source/553-dl-01.pdf#page=16
[553-scenes]: https://www.watts.com/dfsmedia/0533dbba17714b1ab581ab07a4cbb521/42964-source/553-dl-01.pdf#page=17
[654-targets]: https://www.watts.com/dfsmedia/0533dbba17714b1ab581ab07a4cbb521/81803-source/638820695340000000/654-d-03.pdf#page=14
[654-display]: https://www.watts.com/dfsmedia/0533dbba17714b1ab581ab07a4cbb521/81803-source/638820695340000000/654-d-03.pdf#page=17
[654-system]: https://www.watts.com/dfsmedia/0533dbba17714b1ab581ab07a4cbb521/81803-source/638820695340000000/654-d-03.pdf#page=21
[654-track]: https://www.watts.com/dfsmedia/0533dbba17714b1ab581ab07a4cbb521/81803-source/638820695340000000/654-d-03.pdf#page=24
[client-devices]: https://github.com/jameshilliard/tekmar-tn4/blob/master/docs/devices.md
[writes]: https://github.com/jameshilliard/tekmar-tn4-firmware/blob/master/docs/tn4-blocks.md#addressed-writes
