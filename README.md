# anvil-circuits

Electronics for anvil: KiCad round-trip, circuit simulation and
microcontroller emulation, as a separate service that the anvil CAD/physics
app talks to.

Status: being planned. Nothing works yet.

## Why a separate project

anvil answers "what does this physical part do under load, heat or a
field". This project answers "what does this circuit and its firmware do".
They need different specialists, change for different reasons and fail
differently, so they are two projects joined by a narrow interface (chip
power out to anvil's heat solver, board geometry out to anvil's CAD).

## Limitations

Everything. See the plan once it exists.
