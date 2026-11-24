"""Probe: what pcbnew's Python API gives headlessly (outline, footprints, courtyards, pads)."""
import sys, time, json
t0 = time.time()
import pcbnew
t1 = time.time()
b = pcbnew.LoadBoard(sys.argv[1])
t2 = time.time()
mm = pcbnew.ToMM
bb = b.GetBoardEdgesBoundingBox()
outline = pcbnew.SHAPE_POLY_SET()
ok = b.GetBoardPolygonOutlines(outline, True)
pts = [(mm(p.x), mm(p.y)) for p in outline.Outline(0).CPoints()] if ok else []
thick = mm(b.GetDesignSettings().GetBoardThickness())
fps = []
for fp in b.GetFootprints():
    cy = fp.GetCourtyard(pcbnew.F_CrtYd if not fp.IsFlipped() else pcbnew.B_CrtYd)
    cbb = cy.BBox() if cy.OutlineCount() else fp.GetBoundingBox(False)
    fps.append({"ref": fp.GetReference(), "value": fp.GetValue(),
                "pos_mm": [mm(fp.GetPosition().x), mm(fp.GetPosition().y)],
                "rot_deg": fp.GetOrientationDegrees(), "side": "bottom" if fp.IsFlipped() else "top",
                "courtyard_mm": [mm(cbb.GetWidth()), mm(cbb.GetHeight())],
                "pads": len(fp.Pads()),
                "models": [m.m_Filename for m in fp.Models()]})
print(json.dumps({"import_s": round(t1-t0,3), "load_s": round(t2-t1,3),
  "thickness_mm": thick, "edges_bbox_mm": [mm(bb.GetWidth()), mm(bb.GetHeight())],
  "outline_pts": len(pts), "copper_layers": b.GetCopperLayerCount(),
  "tracks": len(b.GetTracks()), "footprints": len(fps), "sample": fps[:3]}, indent=1))
