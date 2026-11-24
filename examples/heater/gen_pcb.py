"""Generate heater.kicad_pcb with KiCad's own pcbnew API (run inside KiCad's Python).

    AppRun python3.11 examples/heater/gen_pcb.py NETS.json FOOTPRINT_DIR

NETS.json is {"nets": {ref: {pad: net}}, "paths": {ref: "/<symbol uuid>"},
"values": {ref: value}} from the schematic (gen_board.sh makes it). Footprints
come from KiCad's library; placement is fixed here. The board
is placed but NOT routed: the thermal and power story does not need copper
in v1 (anvil gets the board as a slab plus component bodies), and a
hand-written router would be worse than routing it in KiCad. DRC therefore
reports the unrouted connections, and nothing else.

Placement intent: the 5 W heater resistor runs along the top edge, the
IRLZ44N stands next to it, and the NTC sits right under the heater, so the
controller senses the thing it heats.
"""

import json
import sys

import pcbnew

data = json.load(open(sys.argv[1]))
nets_by_ref = data["nets"]          # {ref: {pad: net}}, unconnected-* nets included
paths = data["paths"]               # {ref: "/<symbol uuid>"} links footprints to symbols
values = data["values"]             # {ref: value} so the board matches the schematic
FP = sys.argv[2]
mm = pcbnew.FromMM

# ref: (library, footprint, x, y, angle) in mm, board origin at (100, 100)
PLACE = {
    "A1": ("Module", "Arduino_Nano", 106, 156, 90),       # along the bottom edge, USB left
    "J1": ("TerminalBlock_Phoenix", "TerminalBlock_Phoenix_MKDS-1,5-2-5.08_1x02_P5.08mm_Horizontal",
           106, 112, 270),
    "C1": ("Capacitor_THT", "CP_Radial_D8.0mm_P3.50mm", 112, 126, 0),
    "R5": ("Resistor_THT", "R_Axial_Power_L25.0mm_W6.4mm_P30.48mm", 132, 106, 0),
    "TH1": ("Resistor_THT", "R_Axial_DIN0207_L6.3mm_D2.5mm_P10.16mm_Horizontal", 140, 114, 0),
    "R3": ("Resistor_THT", "R_Axial_DIN0207_L6.3mm_D2.5mm_P10.16mm_Horizontal", 140, 120, 0),
    "Q1": ("Package_TO_SOT_THT", "TO-220-3_Vertical", 168, 124, 0),
    "R1": ("Resistor_THT", "R_Axial_DIN0207_L6.3mm_D2.5mm_P10.16mm_Horizontal", 132, 128, 0),
    "R2": ("Resistor_THT", "R_Axial_DIN0207_L6.3mm_D2.5mm_P10.16mm_Horizontal", 132, 134, 0),
    "R4": ("Resistor_THT", "R_Axial_DIN0207_L6.3mm_D2.5mm_P10.16mm_Horizontal", 152, 134, 0),
    "D1": ("LED_THT", "LED_D5.0mm", 170, 146, 0),
}
OUTLINE = (100, 100, 180, 160)  # x0, y0, x1, y1: 80 x 60 mm

board = pcbnew.CreateEmptyBoard()
board.GetDesignSettings().SetBoardThickness(mm(1.6))
netinfo = {}
for ref, pads in nets_by_ref.items():
    for net in pads.values():
        if net not in netinfo:
            ni = pcbnew.NETINFO_ITEM(board, net)
            board.Add(ni)
            netinfo[net] = ni

for ref, (lib, name, x, y, ang) in PLACE.items():
    fp = pcbnew.FootprintLoad(f"{FP}/{lib}.pretty", name)
    if fp is None:
        raise SystemExit(f"footprint {lib}:{name} not found")
    fp.SetReference(ref)
    fp.SetValue(values[ref])
    fp.SetFPIDAsString(f"{lib}:{name}")
    fp.SetPath(pcbnew.KIID_PATH(paths[ref]))
    board.Add(fp)
    fp.SetPosition(pcbnew.VECTOR2I(mm(x), mm(y)))
    fp.SetOrientationDegrees(ang)
    for pad in fp.Pads():
        net = nets_by_ref.get(ref, {}).get(pad.GetNumber())
        if net:
            pad.SetNet(netinfo[net])

x0, y0, x1, y1 = OUTLINE
for a, b in (((x0, y0), (x1, y0)), ((x1, y0), (x1, y1)), ((x1, y1), (x0, y1)), ((x0, y1), (x0, y0))):
    seg = pcbnew.PCB_SHAPE(board)
    seg.SetShape(pcbnew.SHAPE_T_SEGMENT)
    seg.SetStart(pcbnew.VECTOR2I(mm(a[0]), mm(a[1])))
    seg.SetEnd(pcbnew.VECTOR2I(mm(b[0]), mm(b[1])))
    seg.SetLayer(pcbnew.Edge_Cuts)
    seg.SetWidth(mm(0.1))
    board.Add(seg)

board.Save(sys.argv[3] if len(sys.argv) > 3 else "heater.kicad_pcb")
print(f"placed {len(PLACE)} footprints, {len(netinfo)} nets")
