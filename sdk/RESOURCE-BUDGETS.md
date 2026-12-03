# SDK resource baseline (pre-RC)

These are development measurements and regression limits, not frozen 1.0
budgets. Values are bytes. The static floors below apply to SDK build output;
they do not expand the writable flash ranges or change deployment permissions.

| Build target / region | Capacity | Observed span | Remaining | Pre-RC static floor |
| --- | ---: | ---: | ---: | ---: |
| `stm32-watch` / application Flash | 227,328 | 211,112 | 16,216 | 12,288 |
| `stm32-watch` / main RAM | 65,536 | 59,848 | 5,688 | 4,096 |
| `bw16-experience` / main image strict target | 999,424 | 970,752 | 28,672 | 16,384 |
| `bw16-experience` / shared extension region | 987,136 | 144,848 | 842,288 | Hard range only; not an App budget |
| `bw16-experience` / KM4 nonsecure RAM | 487,424 | 475,040 | 12,384 | 8,192 |

The STM32 observation is Dashboard build `cbe119d8471bc225f21fa596566ab937`
(ELF SHA-256 `26634b47187f6bc467975717863d6cdefbe8b0e5a2d34d6ff10acd13e0ef951e`).
The BW16 observation is the offline Reflex pair (`efb1e4dd…` main /
`b56470a2…` extension). A distinct, marked Reflex pair (`92e0b6b7…` main /
`8637afd9…` extension) was installed and passed a separate system OLED
handover check. That check did not launch Reflex, measure BW16 runtime
memory or verify physical input and exit (A6). The local
no-App controls linked 202,488 B Flash / 59,192 B main RAM (STM32 offset
build) and 966,656 B main / 475,008 B KM4 RAM (BW16). The STM32 offset
control also passed installation/readback, CDC recovery and the existing
BW16 UI ownership/OLED return check. It did not test physical menu input,
phone BLE traffic or STOP2. The BW16 no-App observation is offline only.

RAM spans run from the region start to the furthest allocated end, including
alignment gaps; the STM32 value includes linker heap/stack reserves, and
neither value is available runtime heap. The STM32 RAM2 bank was unused.
The BW16 RAM value includes the reserved FreeRTOS pool, not the separate
MSP region. The BW16 extension margin cannot be added to the main margin.
The SDK build rejects output below a static floor before producing a
successful build receipt; the checker does not estimate memory remaining
during execution.

## Observed runtime: STM32 Dashboard

The first post-install App proof stopped after entry with an unexpected
cleanup record before a frame was verified. The cause was not captured.
A separate diagnostic on the same installed image passed; a new steady-state
batch then reached the original root in all ten sessions after synthetic BACK.
All three sensor samples were valid in each session, and all ten recovered
root frames matched their entry pixels. This does not establish physical
button operation or first-run reliability.

| Measurement | Capacity | Lowest measured remaining |
| --- | ---: | ---: |
| FreeRTOS heap, boot-to-sample low-water | 32,768 | 1,520 |
| UI task stack, boot-to-sample low-water | 6,144 | 4,136 |
| NanoUI pool, entry/exit snapshots | 14,336 | 11,536 (largest free block 10,716) |
| NanoUI pool, session minimum free payload | 14,336 | 10,744 |

The allocator tracks transient free payload after each allocation, not just at
frame boundaries. Its session minimum covers entry through root restoration and
includes UI framework work and allocator block headers. The reported largest
free block is still an entry/exit snapshot, not its minimum during execution.
Each steady-state session returned to the same exit free space. A prior
instrumented build dropped 68 B free and 60 B in its largest block on first
use, then stabilized; that first-use delta is not explained. The heap and stack
figures are low-water marks of this build, not limits for arbitrary apps, and
do not measure the STM32 MSP/interrupt stack. Legacy proofs without snapshots
report `memory_bytes: null`; those with snapshots but no allocator low-water
mark omit `ui_session_min`.

## Observed runtime: BW16 Reflex memory probe

Main `1001e62b…` / extension `e8a27c91…` ran on the development watch.
The capture used USB CDC logical keys, contained 83 history events with
no gaps, and confirmed frame return and STM32 display restoration.
It received four heap and four stack samples, with no rejected or truncated
samples (`sdk-a9-stm32-prep-20261121/bw16-memory-interleaved/report.json`).

| Measurement | Lowest measured remaining |
| --- | ---: |
| Shared FreeRTOS heap | 204,608 |
| Main task stack | 14,692 |
| UART task stack | 2,504 |

These values are cumulative since BW16 boot or task creation; they do not
isolate App allocations or include the separate 4 KiB C library heap.
They apply to the instrumented image and tested route, not to arbitrary Apps.

## A9 system regression and remaining limits

Separate development runs recorded ten continuous Reflex sessions per target
using USB CDC logical keys, and three paired cold starts. These are not
physical-button evidence. The no-SDK-App STM32 control confirmed display and
USB behavior and logged a 14 s QMI STOP2 wake ending with working CDC. The
entire operator-observed window was not independently shown to be reset-free.
The standard A7 candidate on development watch `208F398D4834` passed a
Windows BLE smoke on 2026-11-22: GATT discovery, notification subscription,
code-auth acknowledgement, and an exact `TEST` challenge echo (`BLE_SMOKE_PASS`,
exit 0). This is the application GATT path, not a Flutter end-to-end test.

On the no-App bench, STM32 MSP painting found 136 B used (a lower bound)
and 632 B untouched out of 768 B before, during and after BLE. Ordinary BLE
startup passed the UART probe; STOP restored Clock and advertising ceased.

In ten archived BW16 Reflex cycles and the standard A7 candidate's paired
run, each USART1 framing error occurred at `BOOT_END` or `PowerOff` (22
total). Startup FE preceded the first mode TX by 1,366–1,367 ms and preceded
successful RX preparation; all eleven sessions closed successfully. The
separate gap-free no-App BLE startup trace shows the receive error counter
incrementing across FE without a change in the parser or queue counters,
then a successful UART probe. Shutdown likewise reached `BLE_OFF_COMPLETE`
and restored Clock. This bounds observed functional impact, not electrical
cause or raw bytes lost: the callback records the HAL error and status,
then aborts and rearms RX without capturing the affected bytes.

The earlier STM32 first-run interruption and first-use pool delta were not
attributed. Freeze operational minima only against measured workloads and
a pinned release candidate.
