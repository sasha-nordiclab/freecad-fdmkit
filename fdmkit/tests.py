"""fdmkit selftest: builds throwaway parts through run() in hidden documents."""
import math
import os
import time

import FreeCAD as App
import Part

from . import (_HELP, PARAMS, V, _aliases, _bad, _body, _dirty, _expr, _init, _pairs, _ref,  # noqa: F401
               _saved, _sk_issue, _tipvol, run)


def selftest():
    """Build a throwaway part through run(); one line with the failures."""
    from . import _PREF
    par = App.ParamGet(_PREF)
    scripts = par.GetString('Scripts', '')
    par.SetString('Scripts', '')        # the profile's project scripts (use()) stay out of the checks
    try:
        return _selftest()
    finally:
        par.SetString('Scripts', scripts)


def _selftest():
    prev = App.ActiveDocument.Name if App.ActiveDocument else None
    picked = []
    if App.GuiUp:
        import FreeCADGui as Gui
        picked = [(s.DocumentName, s.ObjectName, list(s.SubElementNames) or [''])
                  for s in Gui.Selection.getSelectionEx('', 0)]
    d = App.newDocument('fdmkit_selftest', 'fdmkit_selftest', True, True)
    App.setActiveDocument(d.Name)
    _init(d)
    res = []

    def ck(label, expr, test):
        r = run(expr).split(' | FreeCAD report:')[0]
        try:
            ok = bool(test(r))
        except Exception:
            ok = False
        res.append((label, ok, r))

    def ck_for(out):       # the same check, collecting into another list
        def ck2(label, expr, test):
            ck(label, expr, test)
            out.append(res.pop())
        return ck2

    def setup_failed(e):    # a line between two checks raised: report it and keep the results so far
        return ('setup', False, f'tests.py:{e.__traceback__.tb_lineno} {type(e).__name__}: {e}')

    ok = lambda r: ': OK' in r or r.startswith('P:')
    dof0 = lambda r: r.endswith('DoF 0')
    try:
        ck('P', "P(width=40, depth=20, height=5, r_c=3)", ok)
        ck('P_reserved', "P(h=1)", lambda r: r.startswith('ERR') and 'h' not in _aliases(d.getObject(PARAMS)))
        res.append(('expr_lt', _expr('width<depth ? width : <<pad>>.Length') ==
                    'params.width<params.depth ? params.width : <<pad>>.Length', _expr('width<depth')))
        ck('help', "?help()", lambda r: all(f'{t}: ' in r for t in _HELP) and 'cam_job' in r)
        ck('help_topic', "?help('cam')", lambda r: 'cam_job' in r and 'cam_slot' in r)
        ck('help_unknown', "?help('nosuch')", lambda r: 'ERR' in r and 'cam:' in r)
        ck('body', "body('Extra')", lambda r: r.startswith('Extra: OK') and _body(d).Name == 'Extra')
        ck('body_exists', "body('Extra')", lambda r: r.startswith('ERR'))
        d.removeObject('Extra')
        ck('plane', "plane('base', 'XY')", ok)
        ck('sk', "sk('outline', 'base')", ok)
        ck('rect', "rect('outline', 'width', 'depth')", dof0)
        ck('fil', "fil('outline', (20, 10), 'r_c')", dof0)
        ck('circ', "circ('outline', 6, -12, 0)", dof0)
        ck('slot', "slot('outline', 14, 4, 0, -6.5)", dof0)
        ck('poly', "poly('outline', [(10, 2), (16, 2), (13, 7)])", dof0)
        ck('pad', "pad('outline', 'height')", lambda r: 'bb 40.0x20.0x5.0' in r)
        v5 = _tipvol(d)
        ck('drive', "P(height=6)", lambda r: abs(_tipvol(d) / v5 - 1.2) < 1e-6)
        # info(): what reads ask, in one line, changing nothing
        ck('info_doc', "?info()", lambda r: r.startswith('fdmkit_selftest: no file') and 'bodies: Body (' in r
           and 'params 4 aliases' in r)
        ck('info_feature', "?info('pad')",
           lambda r: r.startswith('pad Pad | in Body #') and 'TIP' in r and 'Length=6 (params.height)' in r
           and 'Profile=outline' in r and ' bb x -20..20 y -10..10 z 0..6' in r and 'tool bb' in r
           and not any('Touched' in o.State for o in d.Objects))
        ck('info_sketch', "?info('outline')",
           lambda r: 'on base' in r and 'DoF 0' in r and 'r1_w=40 (params.width)' in r and 'profile of: pad' in r
           and 'geometry: g' in r)
        ck('info_body', "?info('Body')", lambda r: r.startswith('Body Body | tip pad') and ' V ' in r)
        ck('info_face', "?info('pad', faces='plane Z')", lambda r: '+Z x1: Face' in r and 'at 6 A' in r and '-Z x1: Face' in r)
        ck('info_sub', "?info('pad.Face1')", lambda r: r.startswith('pad.Face1 ') and ' edges' in r)
        ck('info_cyl', "?info('pad', faces='cyl 6')", lambda r: 'Ø6 Z x2: Face' in r and 'Ø4' not in r)
        ck('info_miss', "?info('padd')", lambda r: 'not found' in r and 'did you mean pad' in r)
        ck('sk_xz', "sk('prof', 'XZ')", ok)
        ck('rect_bl', "rect('prof', 4, 3, 0, 'height', at='bl')", dof0)
        ck('revolve_start', "revolve('prof', start='offset', offset=0)",
           lambda r: 'bb 40.0x20.0x9.0' in r and d.getObject('revolution').StartType == 'Offset')
        ck('plane_expr', "plane('top', 'base', 'height')", lambda r: r.endswith('z 6'))
        ck('sk_top', "sk('holes', 'top')", ok)
        ck('circ_top', "circ('holes', 4, 12, -5)", dof0)
        n = len(d.Objects)
        ck('rollback', "rect('holes', 'nosuch', 5)",
           lambda r: r.startswith('ERR') and len(d.Objects) == n and _sk_issue(d.getObject('holes')) == '')
        ck('batch_rollback', "sk('b2', 'top'); circ('b2', 3, -15, -6); nosuch()",
           lambda r: r.startswith('ERR step 3') and d.getObject('b2') is None)
        n = len(d.Objects)
        ck('pocket_noop', "sk('far', 'top'); circ('far', 3, 60, 0); pocket('far', 2, reverse=True)",
           lambda r: 'changed nothing' in r and len(d.Objects) == n)
        ck('parse_hint', "chk(); ?d", lambda r: r.startswith('ERR parse') and "'?'" in r)
        vo = _body(d).ViewObject if App.GuiUp else None
        if vo:      # a red Body with a grey Tip: the pocket must take the Body's red, not that grey
            vo.ShapeColor = (0.8, 0.1, 0.1)
            _body(d).Tip.ViewObject.ShapeColor = (0.5, 0.5, 0.5)
        ck('pocket', "pocket('holes')", lambda r: r.startswith('pocket: OK'))
        if vo:
            c = tuple(round(x, 2) for x in d.getObject('pocket').ViewObject.ShapeAppearance[0].DiffuseColor[:3])
            res.append(('look_body', c == (0.8, 0.1, 0.1), f'pocket colour {c}'))
        ck('undo', "undo()", lambda r: d.getObject('pocket') is None)
        ck('dim', "dim('outline', 'r1_w', 'width + 2')", lambda r: 'bb 42.0x' in r)
        ck('chk', "chk()", lambda r: r.startswith('OK'))
        ck('undo_after_err', "nosuch()", lambda r: r.startswith('ERR'))
        ck('undo_refuses', "undo()", lambda r: 'rolled back' in r and d.getObject('pad') is not None)
        ck('read_discards', "?App.ActiveDocument.getObject('outline').Label = 'renamed'",
           lambda r: d.getObject('outline').Label == 'outline')
        # hints on the wrong guesses: from the object itself, so they follow the FreeCAD version
        ck('hint_case', "?App.Vector(1, 2, 3).X", lambda r: r.endswith('hint: did you mean x'))
        ck('hint_renamed', "?App.ActiveDocument.getObject('outline').Support", lambda r: 'did you mean AttachmentSupport' in r)
        ck('hint_none', "?App.ActiveDocument.getObject('nosuch').Shape", lambda r: 'hint: a lookup gave None' in r)
        ck('hint_private', "?_body", lambda r: r.endswith('fdmkit._body'))
        ck('hint_typo', "?chek()", lambda r: 'did you mean check' in r)
        ck('hint_module', "?Sketcher.Constraint", lambda r: r.endswith('hint: import Sketcher in the same call'))
        ck('hint_name', "?validate('Drum')", lambda r: 'names do not survive a call' in r)   # not 'variant'
        ck('hint_order', "?Gui.activateDocument('x')", lambda r: 'setActiveDocument' in r)
        ck('hint_immutable', "?setattr(App.ActiveDocument.getObject('outline').Shape, 'Placement', App.Placement())",
           lambda r: 'hint: o.Shape is read-only' in r)
        ck('hint_write', "App.Rotation().inverse()", lambda r: 'did you mean inverted' in r and r.startswith('ERR step 1'))
        ck('result_as_ref', "s = sk('viaref', 'top'); circ(s, 3, 5, 5)",      # helpers return their result line
           lambda r: r.endswith('viaref.c1: DoF 0'))
        ck('why', "why('outline')", lambda r: r.startswith('outline: DoF 0'))
        ck('tree', "tree()", lambda r: 'outline:Sketch DoF0' in r and '*' in r)
        ck('focus', f"focus('{_body(d).Name}'); P(height=6)", lambda r: r.startswith('focus: ') and 'height=6' in r)
        ck('full', "full()", lambda r: r == 'full: no assembly; OK')
        fd = App.newDocument('fdmkit_focus2', 'fdmkit_focus2', True, True)
        _init(fd)
        App.setActiveDocument(fd.Name)
        ck('focus_other_doc', "focus('Body')", lambda r: r == 'focus: Body')
        App.setActiveDocument(d.Name)
        ck('full_names_focus', "full()", lambda r: 'focus still on in fdmkit_focus2' in r)
        App.closeDocument(fd.Name)
        App.setActiveDocument(d.Name)
        ck('full_forgets_closed', "full()", lambda r: r == 'full: no assembly; OK')
        ck('freeze', "freeze('pad')", lambda r: r == 'freeze: 1 objects'
           and 'Freezed' in d.getObject('pad').getStatusString())
        ck('thaw', "thaw('pad')", lambda r: r == 'thaw: 1 objects'
           and 'Freezed' not in d.getObject('pad').getStatusString())
        ck('new', "new('fdmkit_new_probe', hidden=True)", lambda r: r.startswith('fdmkit_new_probe')
           and App.ActiveDocument.getObject(PARAMS) is not None)
        if 'fdmkit_new_probe' in App.listDocuments():
            App.closeDocument('fdmkit_new_probe')
        App.setActiveDocument(d.Name)
        ck('docs_sync', "?1", lambda r: not _undocumented())
        ck('dim_math', "?from fdmkit import drawing; drawing._selftest()", lambda r: 'dim_math OK' in r)
        ck('errors', "App.Console.PrintError('fdmkit selftest probe Error\\n')",
           lambda r: True)
        if App.GuiUp:   # the Report view gets the message from Qt's event loop
            from PySide import QtWidgets
            QtWidgets.QApplication.processEvents()
        ck('errors_list', "errors()", lambda r: 'fdmkit selftest probe Error' in r or not App.GuiUp)
        ck('ns_read', "?(App.ActiveDocument.Name, 'Gui' in globals())",
           lambda r: d.Name in r and 'True' in r)
        ck('ns_write', "App.ActiveDocument.Name", lambda r: r == d.Name)
        ck('freeze_all', "freeze_all()",
           lambda r: r.startswith('freeze_all:') and int(r.split()[1]) > 0
           and 'Freezed' in d.getObject(PARAMS).getStatusString())
        ck('thaw_all', "thaw_all()",
           lambda r: r.startswith('thaw_all:')
           and not any('Freezed' in o.getStatusString() for o in d.Objects))
        ck('freeze_in_batch', "P(height=7); freeze('pad'); nosuch()",      # the freeze command commits inside the batch
           lambda r: r.startswith('ERR step 3') and abs(d.getObject(PARAMS).get('height') - 6) < 1e-9
           and 'Freezed' not in d.getObject('pad').getStatusString())
        nd = App.newDocument('fdmkit_nosheet', 'fdmkit_nosheet', True, True)
        App.setActiveDocument(nd.Name)
        ck('P_read_no_sheet', "P()", lambda r: r.startswith('P:') and not nd.Objects)   # a read creates no sheet
        App.closeDocument(nd.Name)
        App.setActiveDocument(d.Name)
        ck('i10g_video', "i10g_video()",
           lambda r: r.startswith('ERR') and 'no Animation' in r)
        d2 = App.newDocument('fdmkit_263_features', 'fdmkit_263_features', True, True)
        try:
            App.setActiveDocument(d2.Name)
            _init(d2)
            ck('pad_start', "sk('block_sk','XY'); rect('block_sk',20,20); "
               "pad('block_sk',6,start='offset',offset=2)",
               lambda r: 'bb 20.0x20.0x6.0' in r and d2.getObject('pad').StartType == 'Offset'
               and abs(d2.getObject('pad').Shape.BoundBox.ZMin - 2) < 1e-6)
            ck('top_datum', "plane('top','XY',8)", ok)
            ck('pocket_common_start', "sk('common_sk','XY'); circ('common_sk',12); "
               "pocket('common_sk',start='reference',reference='top',operation='common')",
               lambda r: 'pocket: OK' in r and d2.getObject('pocket').Operation == 'Common'
               and d2.getObject('pocket').StartType == 'Reference')
            ck('hole', "sk('hole_sk','top'); circ('hole_sk',3); "
               "hole('hole_sk',3)", lambda r: 'hole: OK' in r)
            ck('groove', "sk('groove_sk','XZ'); rect('groove_sk',1,1,4.5,3.5); "
               "groove('groove_sk')", lambda r: 'groove: OK' in r)
            ck('chk_263', "chk()", lambda r: r.startswith('OK'))
        except Exception as e:
            res.append(setup_failed(e))
        finally:
            App.closeDocument(d2.Name)
            App.setActiveDocument(d.Name)
        d3 = App.newDocument('fdmkit_263_patterns', 'fdmkit_263_patterns', True, True)
        try:
            App.setActiveDocument(d3.Name)
            _init(d3)
            ck('pattern_base', "sk('pattern_base_sk','XY'); rect('pattern_base_sk',40,40); "
               "pad('pattern_base_sk',6)", lambda r: 'bb 40.0x40.0x6.0' in r)
            ck('pattern_source', "plane('pattern_top','XY',6); sk('pattern_hole_sk','pattern_top'); "
               "circ('pattern_hole_sk',4,10,0); pocket('pattern_hole_sk')",
               lambda r: 'pocket: OK' in r)
            ck('polar_suppressed', "polar('pocket',4,suppressed=(2,))",
               lambda r: 'polar: OK' in r
               and list(d3.getObject('polar').SuppressedIndices) == [2])
            ck('polar_reverse', "polar('pocket',2,angle=45,reverse=True,name='polar_rev')",
               lambda r: 'polar_rev: OK' in r and d3.getObject('polar_rev').Reversed
               and any(hasattr(e.Curve, 'Radius') and abs(e.Curve.Center.y + 7.0711) < 1e-3
                       for e in d3.getObject('polar_rev').Shape.Edges))
            ck('linear_grid', "sk('grid_sk','pattern_top'); circ('grid_sk',3,-15,-15); pocket('grid_sk',name='grid_hole'); "
               "linear('grid_hole','X',2,step=30,direction2='Y',count2=2,suppressed=[(1,1)])",
               lambda r: 'linear: OK' in r and list(d3.getObject('linear').SuppressedIndices) == [3]
               and sorted({(round(e.Curve.Center.x), round(e.Curve.Center.y)) for e in d3.getObject('linear').Shape.Edges
                           if hasattr(e.Curve, 'Radius') and abs(e.Curve.Radius - 1.5) < 1e-6})
               == [(-15, -15), (-15, 15), (15, -15)])
            ck('linear_extent', "linear('grid_hole','Y',3,extent=30,name='lin_ext')",
               lambda r: 'lin_ext: OK' in r and d3.getObject('lin_ext').Mode == 'Extent')
            ck('thread_cosmetic', "sk('thread_sk','pattern_top'); circ('thread_sk',3); "
               "hole('thread_sk',3,thread_type='ISOMetricProfile')",
               lambda r: 'hole: OK' in r and d3.getObject('hole').CosmeticThread
               and not d3.getObject('hole').ModelThread)
            ck('chk_patterns', "chk()", lambda r: r.startswith('OK'))
        except Exception as e:
            res.append(setup_failed(e))
        finally:
            App.closeDocument(d3.Name)
            App.setActiveDocument(d.Name)
        d6 = App.newDocument('fdmkit_regions', 'fdmkit_regions', True, True)
        try:
            App.setActiveDocument(d6.Name)
            _init(d6)
            ck('regions', "sk('reg_sk','XY'); rect('reg_sk',40,20); rect('reg_sk',8,8,-10,0); "
               "rect('reg_sk',8,8,10,0); regions('reg_sk')",
               lambda r: '3 regions' in r and 'A 672.0' in r and 'holes 2' in r)
            ck('pad_at', "pad('reg_sk',6,name='base',at=(0,8))",
               lambda r: abs(d6.getObject('base').Shape.Volume - 672 * 6) < 1e-6)
            ck('pad_at_reference', "pad('reg_sk',12,name='boss',at=(-10,0),"
               "start='reference',reference=('reg_sk',(-10,0)))",
               lambda r: abs(_tipvol(d6) - (672 * 6 + 64 * 12)) < 1e-6
               and d6.getObject('boss').StartType == 'Reference')
            ck('pad_at_offset', "pad('reg_sk',2,name='cap',at=[(-10,0)],start='offset',offset=12)",
               lambda r: abs(d6.getObject('cap').Shape.BoundBox.ZMax - 14) < 1e-6)
            ck('pad_at_miss', "pad('reg_sk',2,at=(30,0))",
               lambda r: r.startswith('ERR') and 'outside every region' in r)
            ck('pocket_at', "pocket('reg_sk',2,name='notch',at=(0,8),start='offset',offset=-6)",
               lambda r: 'notch: OK' in r and abs(d6.getObject('notch').Shape.Volume - (4928 - 672 * 2)) < 1e-6)
            ck('undo_notch', "undo()", lambda r: d6.getObject('notch') is None)
            ck('lid', "pad('reg_sk',9,name='lid',at=(10,0))", lambda r: 'lid: OK' in r)
            ck('lint_lost_region', "s=App.ActiveDocument.reg_sk; s.delGeometries([i for i,g in "
               "enumerate(s.Geometry) if hasattr(g,'StartPoint') and 5<min(g.StartPoint.x,g.EndPoint.x) "
               "and max(g.StartPoint.x,g.EndPoint.x)<15]); App.ActiveDocument.recompute(); lint()",
               lambda r: 'lid.Profile: lost' in r and 'remap' in r)
            ck('remap', "remap('lid',(0,8))",
               lambda r: 'lid: OK' in r and d6.getObject('lid').Profile[1] == ['InternalFace1']
               and abs(d6.getObject('lid').Shape.BoundBox.ZMax - 14) < 1e-6)
            ck('revolve_at', "sk('rv','XZ'); rect('rv',3,30,1.5,0); rect('rv',4,4,15,0); "
               "revolve('rv',name='rv_rev',at=(1.5,0))",       # the r 13..17 ring region stays out
               lambda r: 'rv_rev: OK' in r and d6.getObject('rv_rev').Shape.isInside(V(0, 0, -10), 1e-6, True)
               and not d6.getObject('rv_rev').Shape.isInside(V(0, 15, -1), 1e-6, True))
            ck('lint_unused_region', "lint()", lambda r: 'rv: region (15, 0) in no feature' in r)
            ck('regions_users', "regions('rv')", lambda r: '2 regions' in r and r.count('<- rv_rev') == 1)
            import FreeCADGui as Gui
            Gui.Selection.clearSelection()
            ring = next(i for i, f in enumerate(d6.getObject('rv').InternalShape.Faces, 1)
                        if f.isInside(V(15, 0, 0), 1e-6, True))
            Gui.Selection.addSelection(d6.Name, _body(d6).Name, f'rv.InternalFace{ring}')
            ck('sel_region', "?sel()", lambda r: r.startswith(f'rv.InternalFace{ring} ') and r.endswith(' at=(15, 0)'))
            Gui.Selection.clearSelection()
            ck('groove_at', "groove('rv',name='rv_gr',at=(15,0))",
               lambda r: 'rv_gr: OK' in r and not d6.getObject('rv_gr').Shape.isInside(V(15, 0, 1), 1e-6, True)
               and d6.getObject('rv_gr').Shape.isInside(V(0, 0, -10), 1e-6, True))
            ck('lint_regions_used', "lint()", lambda r: 'rv: region' not in r)
        except Exception as e:
            res.append(setup_failed(e))
        finally:
            App.closeDocument(d6.Name)
            App.setActiveDocument(d.Name)
        d4 = App.newDocument('fdmkit_existing_helpers', 'fdmkit_existing_helpers', True, True)
        try:
            App.setActiveDocument(d4.Name)
            _init(d4)
            ck('half', "P(half_width=20,half_height=10); sk('half_sk','XY'); "
               "rect('half_sk','half_width','half_height'); half('half_sk')",
               lambda r: 'half_sk.half: DoF 0' in r)
            ck('half_pad', "pad('half_sk',6)", lambda r: 'pad: OK' in r)
            ck('half_slot', "P(sl=30, sw=10); sk('hs','XY'); slot('hs','sl','sw',5,0); half('hs'); P(sl=40, sw=16)",
               lambda r: 'WARN' not in r and abs(Part.makeFace(d4.getObject('hs').Shape, 'Part::FaceMakerBullseye').Area
                                                 - (24 * 16 + math.pi * 64) / 2) < 1e-6
               and d4.getObject('hs').Shape.BoundBox.YMin > -1e-6)
            ck('half_ears', "P(e1=10, e2=10); sk('he','XY'); rect('he','e1',20,-15,0); rect('he','e2',20,15,0); "
               "half('he'); P(e2=14)", lambda r: abs(d4.getObject('he').Shape.BoundBox.XMax - 22) < 1e-6)
            ck('half_diamond', "sk('hd','XY'); poly('hd',[(-10,0),(0,-6),(10,0),(0,6)]); half('hd')",
               lambda r: 'area 120.0 -> 60.0' in r)
            ck('half_keeps_expr', "P(dx=10, dy=6); sk('hp','XY'); poly('hp',[('-dx',0),(0,'-dy'),('dx',0),(0,'dy')]); "
               "half('hp'); P(dx=14)", lambda r: abs(d4.getObject('hp').Shape.BoundBox.XMax - 14) < 1e-6
               and abs(d4.getObject('hp').Shape.BoundBox.XMin + 14) < 1e-6)
            ck('P_text', "P(oops='2*')", lambda r: r.startswith('ERR') and 'oops' not in _aliases(d4.getObject(PARAMS)))
            ck('sketch_bad_args', "rect('hd',5,5,at='tr')", lambda r: "expected 'c' or 'bl'" in r)
            ck('mirror', "mirror('pad','XZ')", lambda r: 'Mirrored: OK' in r)
            ck('half_drive', "P(half_width=24,half_height=12)",
               lambda r: r.startswith('P:') and d4.getObject('half_sk').DoF == 0
               and abs(d4.getObject('Mirrored').Shape.BoundBox.XLength - 24) < 1e-6
               and abs(d4.getObject('Mirrored').Shape.BoundBox.YLength - 12) < 1e-6)
            ck('move', "plane('later','XY',6); move('later','pad')",
               lambda r: 'later: after pad' in r)
            ck('chk_existing_helpers', "chk()", lambda r: r.startswith('OK'))
        except Exception as e:
            res.append(setup_failed(e))
        finally:
            App.closeDocument(d4.Name)
            App.setActiveDocument(d.Name)
        d5 = App.newDocument('fdmkit_checks', 'fdmkit_checks', True, True)
        live, tmp = d5.Name, None
        try:
            import os
            import tempfile
            App.setActiveDocument(d5.Name)
            _init(d5)
            ck('check_base', "P(blk=20, blk_h=10); sk('blk_sk','XY'); rect('blk_sk','blk','blk'); "
               "pad('blk_sk','blk_h')", lambda r: 'bb 20.0x20.0x10.0' in r)
            ck('check', "check()", lambda r: r.startswith('check: OK 1 bodies'))
            z5 = lambda: d5.getObject('pad').Shape.BoundBox.ZLength
            # a reverted trial leaves no recompute debt, no stale sketch DoF and no error behind
            clean = lambda: not any('Touched' in o.State or _bad(o) for o in d5.Objects) \
                and d5.getObject('blk_sk').DoF == 0 and d5.recompute() == 0
            u5 = d5.UndoCount
            ck('case', "case('blk_h', 14)",
               lambda r: r.startswith('case blk_h=14: OK') and abs(z5() - 10) < 1e-6 and clean()
               and d5.UndoCount == u5)
            ck('case_read', "?case('blk_h', 14); App.ActiveDocument.getObject('pad').Label = 'zz'",
               lambda r: d5.getObject('pad').Label == 'pad' and clean())      # still discarded after case()
            ck('case_then_edit', "case('blk_h', 14); P(blk_h=12)",
               lambda r: 'blk_h=14: OK' in r and abs(z5() - 12) < 1e-6)
            ck('case_undo', "undo()", lambda r: abs(z5() - 10) < 1e-6)            # one call, one undo step
            ck('case_pending', "P(blk=21); case('blk_h', 14)",                   # an edit before it: restored by value
               lambda r: 'blk_h=14: OK' in r and abs(z5() - 10) < 1e-6
               and abs(d5.getObject('pad').Shape.BoundBox.XLength - 21) < 1e-6)
            ck('rollback_clean', "P(blk_h=13); nosuch()",
               lambda r: 'rolled back' in r and abs(z5() - 10) < 1e-6 and clean())
            ck('rollback_error', "P(blk_h=0)",                                   # the pad's error must not stick
               lambda r: r.startswith('ERR') and 'pad' in r and abs(z5() - 10) < 1e-6 and clean())
            ck('read_clean', "?P(blk_h=13)", lambda r: 'blk_h=13' in r and abs(z5() - 10) < 1e-6 and clean())
            ck('settle_edit', "P(blk_h=10.5)", lambda r: abs(z5() - 10.5) < 1e-6)   # and a real edit still propagates
            ck('settle_reset', "P(blk=20, blk_h=10)", lambda r: abs(z5() - 10) < 1e-6)
            ck('lint_ok', "lint()", lambda r: r == 'lint: OK')
            ck('lint_traps', "plane('blk_top','XY','blk_h'); sk('csk_sk','blk_top'); circ('csk_sk',3); "
               "hole('csk_sk',3,depth=3); h=App.ActiveDocument.getObject('hole'); "
               "h.HoleCutType='Countersink'; h.HoleCutCountersinkAngle=90; h.HoleCutDiameter=6; "
               "s=App.ActiveDocument.getObject('blk_sk'); s.MapMode='Deactivated'; "
               "s.Placement=App.Placement(App.Vector(0,0,0.5),App.Rotation()); App.ActiveDocument.recompute(); lint()",
               lambda r: 'countersink apex' in r and 'blk_sk: placed by numbers' in r)
            pad_ = d5.getObject('pad')
            zf = {round(f.BoundBox.ZMin, 6): i for i, f in enumerate(pad_.Shape.Faces, 1)
                  if f.Surface.TypeId == 'Part::GeomPlane' and abs(f.BoundBox.ZLength) < 1e-9}
            import FreeCADGui as Gui
            Gui.Selection.clearSelection()
            b5 = _body(d5)
            for z in (min(zf), max(zf)):
                Gui.Selection.addSelection(d5.Name, b5.Name, f'{pad_.Name}.Face{zf[z]}')
            ck('sel', "?sel()", lambda r: ('distance 10.5' in r or 'distance 10' in r)
               and r.startswith(f'{pad_.Name}.Face{zf[min(zf)]} ')   # the feature, not 'Body.FaceN'
               and abs(_ref(r.split()[0])[0].getSubObject(r.split()[0].split('.')[1]).BoundBox.ZMin - min(zf)) < 1e-6)
            Gui.Selection.clearSelection()
            ck('pdf_guard', "?TechDrawGui.exportPageAsPdf", lambda r: 'crashes' in r)
            tmp = tempfile.mkdtemp(prefix='fdmkit_')
            fn = os.path.join(tmp, 'fdmkit_checks.FCStd')
            d5.saveAs(fn)
            t0 = _saved[d5.Name] = time.time() - 301      # autosave is due
            _dirty.discard(d5.Name)
            ck('autosave_idle', "tree()", lambda r: _saved[d5.Name] == t0)      # nothing changed: no save
            ck('autosave_dirty', "P(blk_h=11)", lambda r: _saved[d5.Name] > t0 + 300 and d5.Name not in _dirty)
            # use(): a project script kept in the namespace of every call made in its folder
            from . import _script_set
            script = os.path.join(tmp, 'proj.py')

            def write(text):
                with open(script, 'w', encoding='utf-8') as f:
                    f.write(text)
            write('import math\nLIMIT = 3\ndef twice(x):\n    return 2 * x * len(App.listDocuments()) ** 0\n'
                  'def check():\n    return "mine"\n')
            ck('use', "use('proj.py'); twice(2)", lambda r: r == 'use: proj.py: twice (the kit keeps its own check) ; 4')   # same call already
            ck('use_next_call', "?twice(LIMIT), check()[:9]", lambda r: r == "(6, 'check: OK')")     # kit names stay
            write('LIMIT = 50\ndef twice(x):\n    return 2 * x\n')
            ck('use_reload', "?twice(LIMIT)", lambda r: r == '100')
            write('def twice(x:\n')
            ck('use_broken', "?1", lambda r: r.startswith('1 | script proj.py:1 SyntaxError'))
            write('def twice(x):\n    return 2 * x\n')
            ck('use_list', "?use()", lambda r: r == 'use: proj.py: twice')
            App.setActiveDocument(d.Name)       # no saved document active: the scripts of the only folder that has any
            ck('use_no_doc_active', "?twice(1)", lambda r: r == '2')
            _script_set('/fdmkit_other', ['/fdmkit_other/x.py'])      # two folders: none is picked, the hint says why
            ck('use_other_folder', "?twice(1)", lambda r: 'NameError' in r and 'use(path)' in r and 'fdmkit_other' in r)
            _script_set('/fdmkit_other', None)
            App.setActiveDocument(d5.Name)
            ck('use_off', "use(None)", lambda r: r.startswith('use: no scripts'))
            ck('use_gone', "?twice(1)", lambda r: 'NameError' in r)
            App.setActiveDocument(d.Name)       # no saved document active: an absolute path, kept for its folder
            ck('use_no_doc', f"use({script!r})", lambda r: r == 'use: proj.py: twice')
            App.setActiveDocument(d5.Name)
            ck('use_by_folder', "?twice(1)", lambda r: r == '2')
            ck('use_off_again', "use(None)", lambda r: r.startswith('use: no scripts'))
            ck('reopen', "reopen(True)", lambda r: r.startswith('reopen: OK'))
            live = App.ActiveDocument.Name
        except Exception as e:
            res.append(setup_failed(e))
        finally:
            if live in App.listDocuments():
                App.closeDocument(live)
            App.setActiveDocument(d.Name)
            if tmp:
                import shutil
                shutil.rmtree(tmp, ignore_errors=True)
        d8 = App.newDocument('fdmkit_pairs', 'fdmkit_pairs', True, True)
        try:    # check() remembers the intersection of a pair per shape and relative placement
            App.setActiveDocument(d8.Name)
            pa, pb = d8.addObject('Part::Box', 'PA'), d8.addObject('Part::Box', 'PB')
            pb.Placement.Base = V(5, 0, 0)
            d8.recompute()
            key = (d8.Name, 'PA', 'PB')
            ck('pairs', "check('PA','PB')", lambda r: 'PA x PB 500 mm3' in r)
            e8 = _pairs.get(key)
            ck('pairs_cached', "check('PA','PB')", lambda r: 'PA x PB 500 mm3' in r and _pairs.get(key) is e8)
            pb.Placement.Base = V(8, 0, 0)
            d8.recompute()
            ck('pairs_moved', "check('PA','PB')", lambda r: 'PA x PB 200 mm3' in r)
            pa.Height = 5
            d8.recompute()
            ck('pairs_reshaped', "check('PA','PB')", lambda r: 'PA x PB 100 mm3' in r)
        except Exception as e:
            res.append(setup_failed(e))
        finally:
            App.closeDocument(d8.Name)
            App.setActiveDocument(d.Name)
        d6 = App.newDocument('fdmkit_cnc', 'fdmkit_cnc', True, True)
        try:
            App.setActiveDocument(d6.Name)
            _init(d6)
            ck('cnc_base', "P(cb=20, cb_h=10); sk('cb_sk','XY'); rect('cb_sk','cb','cb'); pad('cb_sk','cb_h')",
               lambda r: 'bb 20.0x20.0x10.0' in r)
            ck('cnc_ok', "cnc()", lambda r: r.startswith('cnc: OK 1/1'))
            ck('cnc_pocket', "plane('cb_top','XY','cb_h'); sk('cb_pk','cb_top'); rect('cb_pk',6,6); "
               "pocket('cb_pk',3)", lambda r: 'pocket: OK' in r)
            ck('cnc_corner', "cnc()", lambda r: r.startswith('cnc: ERR 0/1') and 'corner' in r)
            ck('cnc_show', "cnc_show(); cnc_restore()", lambda r: 'cnc_restore: 1 objects' in r)
            ck('cnc_radius_bare', "P(CncCornerRadius=0.5); cnc()", lambda r: 'cnc: ERR 0/1 bodies, Ø1 ' in r)
            ck('cnc_skip_str', "cnc(skip='Body')", lambda r: 'no bodies to check' in r)
            ck('cam_job', "cam_job('JobT', 'Body', cutter=2)", lambda r: r.startswith('cam_job: OK JobT'))
            ck('cam_not_bit', "chk()", lambda r: r.startswith('OK pocket'))   # not the end mill's Body
            ck('cam_slot', "cam_slot('JobT', (-5, 8, 10), (5, 8, 10), 1)", lambda r: r.startswith('cam_slot: OK'))
            ck('cam_bodies', "check()", lambda r: r.startswith('check: OK 1 bodies'))
            ck('cam_del', "cam_del('JobT')", lambda r: r == 'cam_del: JobT'
               and not [o for o in d6.Objects if o.TypeId.startswith('Path') or getattr(o, 'BitBody', None)])
        except Exception as e:
            res.append(setup_failed(e))
        finally:
            App.closeDocument(d6.Name)
            App.setActiveDocument(d.Name)
        d7 = App.newDocument('fdmkit_271_patterns', 'fdmkit_271_patterns', True, True)
        try:
            import FreeCADGui as Gui
            App.setActiveDocument(d7.Name)
            _init(d7)
            ck('pat_base', "sk('b7','XY'); rect('b7',60,60); pad('b7',8)", lambda r: 'bb 60.0x60.0x8.0' in r)
            ck('midplane', "plane('t7','XY',8); midplane('m7','XY','t7')", lambda r: 'm7: OK at (0, 0, 4)' in r)
            ck('pat_hole', "sk('h7','m7'); circ('h7',3,10,0); pocket('h7', side='sym')", lambda r: 'pocket: OK' in r)
            ck('circular', "circular('pocket', 2, 8, 5, symmetry=6)",
               lambda r: 'circular: OK' in r and _body(d7).Tip.Name == 'circular')
            ck('pattern_tip', "sk('r7','t7'); circ('r7',3,-20,-20); pocket('r7', name='row7')",
               lambda r: 'row7: OK' in r and d7.getObject('row7').BaseFeature.Name == 'circular')
            hv = math.pi * 1.5 ** 2 * 8
            v0 = d7.getObject('row7').Shape.Volume
            ck('path_pattern', "sk('p7','XY'); poly('p7', [(-20,-20),(20,-20),(20,-19)]); "
               "path_pattern('row7','p7.Edge1',count=5)",
               lambda r: 'path_pattern: OK' in r
               and abs((v0 - d7.getObject('path_pattern').Shape.Volume) / hv - 4) < 1e-6)
            ck('point_noop', "sk('q1','XY'); circ('q1',1,-20,20); point_pattern('row7','q1')",
               lambda r: 'changed nothing' in r and d7.getObject('q1') is None)
            ck('point_pattern', "sk('q3','XY'); circ('q3',1,-20,-20); circ('q3',1,0,25); "
               "point_pattern('row7','q3')", lambda r: 'point_pattern: OK' in r)
            cyl = [f'Face{i}' for i, f in enumerate(d7.getObject('circular').Shape.Faces, 1)
                   if f.Surface.TypeId == 'Part::GeomCylinder' and abs(f.Surface.Radius - 1.5) < 1e-6]
            Gui.Selection.clearSelection()
            for f in cyl[:2]:
                Gui.Selection.addSelection(d7.Name, _body(d7).Name, f'circular.{f}')
            ck('sel_axes', "?sel()", lambda r: 'angle 0°' in r and 'apart' in r and ' D3 ' in r)
            Gui.Selection.clearSelection()
            ck('mass', "mass(density=7.85)", lambda r: r.startswith('mass: Body: V') and '7.85 g/cm³' in r)
            ck('link_linear', "link_array('Body','linear',count=3,step=70,axis='X')",
               lambda r: '3 links' in r and 'bb 200.0x60.0x8.0' in r)
            ck('link_polar', "link_array('Body','polar',count=4,axis='Z',name='ring4')", lambda r: '4 links' in r)
            asm = d7.addObject('Assembly::AssemblyObject', 'Assembly')
            asm.newObject('Assembly::JointGroup', 'Joints')
            links = []
            for i, x in enumerate((0, 80)):
                lk = asm.newObject('App::Link', f'L{i + 1}')
                lk.LinkedObject, lk.Placement.Base = _body(d7), V(x, 0, 0)
                links.append(lk)
            d7.recompute()
            ck('rigid_group', "rigid_group('L1','L2')", lambda r: 'RigidGroupJoint: OK 2 parts' in r)
            ck('snapshot', "snapshot('open')", lambda r: 'open: OK 2 parts' in r)
            links[1].Placement.Base = V(120, 0, 0)
            ck('snapshot_restore', "snapshot_restore('open', solve=False)",
               lambda r: 'restored 2' in r and abs(links[1].Placement.Base.x - 80) < 1e-9)
            ck('chk_271_patterns', "chk()", lambda r: r.startswith('OK'))
            nested = asm.newObject('Assembly::AssemblyObject', 'SubAsm')
            nested.Placement.Base = V(0, 300, 0)
            lk3 = nested.newObject('App::DocumentObjectGroup', 'SubFolder').newObject('App::Link', 'L3')
            lk3.LinkedObject = _body(d7)        # at the sub-assembly origin: on L1 unless its frame counts
            d7.recompute()
            ck('check_nested', "check('L1','L3')", lambda r: r.startswith('check: OK 2'))
            holder = d7.addObject('App::Part', 'Holder')        # a real feature in a moved container
            holder.Placement.Base = V(0, 0, 500)
            holder.newObject('Part::Box', 'BoxIn')
            d7.recompute()
            ck('check_in_part', "check('BoxIn')", lambda r: r.startswith('check: OK 1'))
            App.setActiveDocument(d.Name)       # link names resolve in the one document that has them
            ck('check_other_doc', "check('L1','L3')", lambda r: r.startswith('check: OK 2'))
            ck('info_other_doc', f"?info('L3', '{d7.Name}#L1')",        # found without activating the document
               lambda r: r.startswith(f'{d7.Name}#L3 Link | in SubFolder | -> ') and f'|| {d7.Name}#L1 Link' in r
               and 'in the document (0, 300, 0)' in r)
            ck('rollback_other_doc', f"App.getDocument('{d7.Name}').addObject('Part::Box','Leak'); nosuch()",
               lambda r: r.startswith('ERR step 2') and 'batch rolled back' in r and d7.getObject('Leak') is None)
            ck('read_other_doc', f"?App.getDocument('{d7.Name}').addObject('Part::Box','Leak2').Name",
               lambda r: r == 'Leak2' and d7.getObject('Leak2') is None)
        except Exception as e:
            res.append(setup_failed(e))
        finally:
            App.closeDocument(d7.Name)
            App.setActiveDocument(d.Name)
        d8 = App.newDocument('fdmkit_271_features', 'fdmkit_271_features', True, True)
        try:
            App.setActiveDocument(d8.Name)
            _init(d8)
            ck('rot_base', "sk('c8','XY'); circ('c8',40); pad('c8',10)", lambda r: 'bb 40.0x40.0x10.0' in r)
            ck('groove_up_to_face', "sk('g8','XZ'); rect('g8',2,2,19,5); "
               "groove('g8', axis='Z', type='up_to_face', up_to='YZ')",
               lambda r: 'groove: OK V 12447.0' in r and d8.getObject('groove').Type == 'UpToFace')
            ck('groove_through', "sk('g9','XZ'); rect('g9',2,1,-19,1); groove('g9', axis='Z', type='through', name='ring')",
               lambda r: 'ring: OK' in r and d8.getObject('ring').Type == 'ThroughAll')
            ck('type_check', "sk('g10','XZ'); rect('g10',1,1,19,8); groove('g10', type='up_to_face')",
               lambda r: 'needs up_to' in r and d8.getObject('g10') is None)
            d8.addObject('PartDesign::Body', 'Shell')     # Thickness fails on the grooved solid (OCC)
            ck('rot_hole', "sk('c9','XY'); circ('c9',40); pad('c9',10,name='shell_pad'); "
               "plane('t8','XY',10); sk('h8','t8'); circ('h8',6,10,0); pocket('h8',4)",
               lambda r: 'pocket: OK' in r and _body(d8).Name == 'Shell')
            pk = d8.getObject('pocket')
            hole_faces = [f'pocket.Face{i}' for i, f in enumerate(pk.Shape.Faces, 1)
                          if (f.Surface.TypeId == 'Part::GeomCylinder' and f.Surface.Radius < 5)
                          or (f.Surface.TypeId == 'Part::GeomPlane' and abs(f.BoundBox.ZMax - 6) < 1e-6
                              and f.BoundBox.XLength < 7)]
            vfull = d8.getObject('shell_pad').Shape.Volume
            ck('defeature', f"defeature({hole_faces!r})",
               lambda r: 'defeature: OK' in r and abs(d8.getObject('defeature').Shape.Volume - vfull) < 1e-3)
            df = d8.getObject('defeature')
            top = next(f'defeature.Face{i}' for i, f in enumerate(df.Shape.Faces, 1)
                       if f.Surface.TypeId == 'Part::GeomPlane' and abs(f.BoundBox.ZMin - 10) < 1e-6)
            ck('thickness', f"thickness({top!r}, 1)",
               lambda r: 'thickness: OK' in r and 'bb 40.0x40.0x10.0' in r
               and d8.getObject('thickness').Shape.Volume < vfull / 3)
            ck('chk_271_features', "chk()", lambda r: r.startswith('OK'))
            # 'Shell' is the last Body (no 3D view: the default target); the first one is reached by name
            ck('sk_body_key', "sk('k8','Body.XY'); circ('k8',4,10,0); pocket('k8',3,reverse=True,name='k8cut')",
               lambda r: 'k8: OK on Body.XY in Body' in r and d8.getObject('k8cut').getParentGeoFeatureGroup().Name == 'Body')
            ck('pattern_own_body', "polar('k8cut',3)",
               lambda r: 'polar: OK' in r and d8.getObject('Body').Tip.Name == 'polar')
            ck('move_own_body', "plane('late8','Body.XY',2); move('late8','pad')",
               lambda r: 'late8: after pad' in r and d8.getObject('Body').Tip.Name == 'polar')
            ck('move_tip', "move('polar','k8cut')", lambda r: d8.getObject('Body').Tip.Name == 'polar')
        except Exception as e:
            res.append(setup_failed(e))
        finally:
            App.closeDocument(d8.Name)
            App.setActiveDocument(d.Name)
        res += _course_check(ck_for)
        res += _upto_check(ck_for)
        App.setActiveDocument(d.Name)
        res.append(_xlink_check())
        desc, ins = _server_texts()
        n = len(ins.encode())   # Claude Code cuts server instructions at 4096; bytes are the safe measure
        res.append(('instructions_len', n <= 4096, f'INSTRUCTIONS {n} bytes, max 4096'))
        res.append(_save_check())
        res += _lock_check()
        res.append(('description_len', len(desc) <= 6000, f'DESCRIPTION {len(desc)} chars, max 6000'))
        App.setActiveDocument(d.Name)
    except Exception as e:
        res.append(setup_failed(e))
    finally:
        App.closeDocument(d.Name)
        if prev and prev in App.listDocuments():
            App.setActiveDocument(prev)
        if App.GuiUp:
            Gui.Selection.clearSelection()
            for dn, on, subs in picked:
                for sub in subs:
                    try:
                        Gui.Selection.addSelection(dn, on, sub)
                    except Exception:
                        pass
    bad = [f'{label}: {r}' for label, good, r in res if not good]
    return f'selftest {len(res) - len(bad)}/{len(res)}' + (' | ' + ' | '.join(bad) if bad else ' OK')


def _course_check(ck_for):
    """The bracket of a beginner course: half a plate mirrored as a whole Body, dress-ups on
    selected edges, a variant Body branching from a feature, export from the history."""
    import shutil
    import tempfile
    res = []
    ck = ck_for(res)
    d9 = App.newDocument('fdmkit_course', 'fdmkit_course', True, True)
    App.setActiveDocument(d9.Name)
    tmp = tempfile.mkdtemp(prefix='fdmkit_export_')
    try:
        _init(d9)
        ck('half_plate', "sk('b','XY'); rect('b',25,50,0,-25,at='bl'); pad('b',5)", lambda r: 'bb 25.0x50.0x5.0' in r)
        ck('mirror_body', "mirror('Body','YZ')",
           lambda r: 'bb 50.0x50.0x5.0' in r and d9.getObject('Body').Tip.Name == 'Mirrored'
           and d9.getObject('Mirrored').TransformMode == 'Whole shape')
        ck('mirror_body_noop', "mirror('Body','YZ')",
           lambda r: 'changed nothing' in r and d9.getObject('Mirrored001') is None)
        ck('fillet_along', "fillet('|Z', 5)",
           lambda r: 'edges 4' in r and abs(d9.getObject('fillet').Shape.Volume - (12500 - (4 - math.pi) * 125)) < 1e-3)
        ck('chamfer_top', "chamfer('>Z', 1)",
           lambda r: 'chamfer: OK' in r and 'edges 8' in r and d9.getObject('Body').Tip.Name == 'chamfer')
        n = len(d9.Objects)
        ck('chamfer_too_big', "chamfer('<Z', 5)",
           lambda r: r.startswith('ERR') and 'reaches the next edge' in r and len(d9.Objects) == n)
        ck('chamfer_point', "chamfer((0, -25, 0), 0.5, name='c_pt')", lambda r: 'c_pt: OK' in r and 'edges 1' in r)
        ck('chamfer_not_tip', "chamfer('pad.Edge1', 1)", lambda r: 'must be on the Tip c_pt' in r)
        ck('chamfer_selector', "chamfer('top', 1)", lambda r: r.startswith('ERR') and "'|Z'" in r)
        vf = d9.getObject('fillet').Shape.Volume
        ck('variant', "variant('fillet', 'Slotted')",
           lambda r: 'Slotted: OK from Body.fillet' in r and 'not shared: chamfer,c_pt' in r
           and abs(d9.getObject('Slotted').Shape.Volume - vf) < 1e-6)
        ck('variant_feature', "sk('vs','Slotted.XY'); slot('vs',10,5); pocket('vs', reverse=True, name='vslot')",
           lambda r: 'vslot: OK' in r and d9.getObject('vslot').getParentGeoFeatureGroup().Name == 'Slotted')
        ck('variant_follows', "dim('b', 'r1_w', 30)",
           lambda r: abs(d9.getObject('Slotted').Shape.BoundBox.XLength - 60) < 1e-6
           and abs(d9.getObject('Body').Shape.BoundBox.XLength - 60) < 1e-6)
        ck('variant_not_feature', "variant('b', 'Bad')", lambda r: 'not a solid feature' in r and d9.getObject('Bad') is None)
        step, mf = os.path.join(tmp, 'pad.step'), os.path.join(tmp, 'slotted.3mf')
        ck('export_history', f"?export({step!r}, 'pad')",
           lambda r: 'bb 30.0x50.0x5.0' in r and os.path.getsize(step) > 1000)
        ck('export_mesh', f"?export({mf!r}, 'Slotted')", lambda r: 'Slotted V' in r and os.path.getsize(mf) > 500)
        ck('export_relative', "?export('a.stl')", lambda r: r.startswith('ERR') and 'absolute path' in r)
        ck('chk_course', "chk('Body'); chk('Slotted')", lambda r: 'ERR' not in r)
        # a profile closed by its numbers only, an open stub and an edge on another edge
        ck('loose_setup', "s = App.ActiveDocument.Slotted.newObject('Sketcher::SketchObject', 'loose'); "
           "s.AttachmentSupport = (App.ActiveDocument.Slotted.Origin.OriginFeatures[3], ['']); s.MapMode = 'FlatFace'; "
           "p = [App.Vector(0,0,0), App.Vector(8,0,0), App.Vector(8,6,0), App.Vector(0,6,0)]; "
           "g = s.addGeometry([Part.LineSegment(p[i], p[(i+1)%4]) for i in range(4)]); "
           "import Sketcher; s.addConstraint([Sketcher.Constraint('Coincident', g[i], 2, g[i+1], 1) for i in range(3)]); "
           "why('loose')",
           lambda r: 'g0.start meets g3.end at (0, 0) without coincident' in r and 'open end' not in r)
        ck('lint_clean_profiles', "lint()", lambda r: 'meets' not in r and 'open end' not in r and 'lies on' not in r)
        n = len(d9.Objects)
        ck('loose_stub', "s = App.ActiveDocument.loose; s.addGeometry(Part.LineSegment(App.Vector(8,6,0), App.Vector(12,9,0))); "
           "s.addGeometry(Part.LineSegment(App.Vector(2,0,0), App.Vector(5,0,0))); why('loose')",
           lambda r: 'open end g4.end (12, 9)' in r and 'g5 lies on g0' in r)
        ck('pad_names_gap', "pad('loose', 2)",
           lambda r: r.startswith('ERR') and 'open end g4.end (12, 9)' in r and len(d9.Objects) == n)
    except Exception as e:
        res.append(('course_setup', False, f'tests.py:{e.__traceback__.tb_lineno} {type(e).__name__}: {e}'))
    finally:
        App.closeDocument(d9.Name)
        shutil.rmtree(tmp, ignore_errors=True)
    return res



def _upto_check(ck_for):
    """Calls a video course leans on: curved slot, pad/pocket up to a face, start on a face of the
    solid, a Hole drilled against the sketch normal and Holes re-drilled from existing edges."""
    res = []
    ck = ck_for(res)
    d = App.newDocument('fdmkit_upto', 'fdmkit_upto', True, True)
    App.setActiveDocument(d.Name)
    vol = lambda n: d.getObject(n).Shape.Volume
    try:
        _init(d)
        ck('upto_block', "sk('c','XY'); rect('c',40,30); pad('c',20); plane('lvl','XY',12)", lambda r: 'lvl: OK' in r)
        ck('pad_up_to', "sk('boss','XY'); circ('boss',6,20,0); pad('boss', up_to='lvl', name='boss_pad')",
           lambda r: 'boss_pad: OK' in r and d.getObject('boss_pad').Type == 'UpToFace'
           and abs(vol('boss_pad') - 24000 - math.pi * 4.5 * 12) < 1e-3)
        ck('pad_length_or_up_to', "sk('x','XY'); circ('x',6,-20,0); pad('x')",
           lambda r: 'length or up_to' in r and d.getObject('x') is None)
        ck('arc_slot', "sk('as','XY'); arc_slot('as', 10, 60, 4, start=-30)",
           lambda r: r.endswith('DoF 0') and abs(d.getObject('as').getDatum('a1_a').Value - 60) < 1e-9)
        ck('arc_slot_bad', "arc_slot('as', 2, 60, 4)", lambda r: r.startswith('ERR') and 'width' in r)
        ck('pocket_up_to', "pocket('as', up_to='lvl', name='slot_cut')",
           lambda r: 'slot_cut: OK' in r
           and abs(vol('boss_pad') - vol('slot_cut') - (10 * math.pi / 3 * 4 + math.pi * 4) * 12) < 1e-3)
        ck('arc_slot_param', "P(slot_r='9 mm', slot_a='40 deg'); sk('as2','XY'); "
           "arc_slot('as2', 'slot_r', 'slot_a', 3, -4, 0, start=160)",
           lambda r: r.endswith('DoF 0') and abs(d.getObject('as2').getDatum('a1_r').Value - 9) < 1e-9
           and abs(d.getObject('as2').getDatum('a1_a').Value - 40) < 1e-9)
        top = next(i for i, f in enumerate(d.getObject('pad').Shape.Faces, 1) if abs(f.CenterOfMass.z - 20) < 1e-6)
        ck('start_on_face', f"sk('st','XY'); circ('st',4,-10,0); "
           f"pad('st', 3, start='reference', reference='pad.Face{top}', name='stud')",
           lambda r: 'stud: OK' in r and abs(d.getObject('stud').Shape.BoundBox.ZMax - 23) < 1e-6)
        ck('hole_reverse', "sk('h','XY'); circ('h',3,-14,10); circ('h',3,-14,-10); hole('h', 3, reverse=True, name='drill')",
           lambda r: 'drill: OK' in r and abs(vol('stud') - vol('drill') - 2 * math.pi * 2.25 * 20) < 1e-3)
        low = [f'drill.Edge{i}' for i, e in enumerate(d.getObject('drill').Shape.Edges, 1)
               if isinstance(e.Curve, Part.Circle) and abs(e.Curve.Radius - 1.5) < 1e-6 and abs(e.CenterOfMass.z) < 1e-6]
        ck('hole_on_edges', f"hole({low!r}, 5, depth=4, name='cbore')",
           lambda r: 'cbore: OK' in r and len(low) == 2
           and abs(vol('drill') - vol('cbore') - 2 * math.pi * (6.25 - 2.25) * 4) < 1e-3)
        ck('hole_on_point', "hole((-14, 10, 20), 4, depth=6, thread_type='ISOMetricProfile', name='tap')",
           lambda r: 'tap: OK' in r and 'M4x0.7 drill 3.3' in r and vol('tap') < vol('cbore'))
        n = len(d.Objects)
        ck('hole_edge_not_round', "hole((20, 15, 10), 3)",
           lambda r: r.startswith('ERR') and 'circular' in r and len(d.Objects) == n)
        ck('chk_upto', "chk()", lambda r: r.startswith('OK'))
        # one part made whole, then two variant Bodies that each cut the other half away
        ck('split_upper', "variant('tap','Upper'); sk('cu','Upper.XZ'); rect('cu',60,40,0,10); pocket('cu', name='cut_u')",
           lambda r: 'cut_u: OK' in r)
        ck('split_lower', "variant('tap','Lower'); sk('cl','Lower.XZ'); rect('cl',60,40,0,10); "
           "pocket('cl', reverse=True, name='cut_l')",
           lambda r: 'cut_l: OK' in r and abs(vol('cut_u') + vol('cut_l') - vol('tap')) < 1e-3
           and all(abs(d.getObject(n).Shape.BoundBox.YLength - 15) < 1e-6 for n in ('cut_u', 'cut_l'))
           and abs(d.getObject('cut_u').Shape.BoundBox.YMin - d.getObject('cut_l').Shape.BoundBox.YMin) > 14)
    except Exception as e:
        res.append(('upto_setup', False, f'tests.py:{e.__traceback__.tb_lineno} {type(e).__name__}: {e}'))
    finally:
        App.closeDocument(d.Name)
    return res


def _save_check():
    """save() inside a batch writes the file only once the batch is committed."""
    import shutil
    import tempfile
    tmp = tempfile.mkdtemp(prefix='fdmkit_save_')
    prev = App.ActiveDocument.Name if App.ActiveDocument else ''
    a = App.newDocument('fdmkit_save', 'fdmkit_save', True, True)
    try:
        _init(a)
        App.setActiveDocument(a.Name)
        r0 = run('save()')                                  # no file yet
        a.saveAs(os.path.join(tmp, 'save.FCStd'))
        t0 = os.path.getmtime(a.FileName)
        time.sleep(0.05)
        r1 = run('P(w=3); save(); nosuch()')                # rolled back: nothing written
        t1 = os.path.getmtime(a.FileName)
        r2 = run('P(w=4); save()')
        t2 = os.path.getmtime(a.FileName)
        r3 = run('?save()')
        r4 = run("freeze('Body'); save()")
        run("thaw('Body')")
        good = (r0.startswith('ERR') and 'no file' in r0 and r1.startswith('ERR step 3') and t1 == t0
                and r2.endswith('save: fdmkit_save') and t2 > t0 and a.Name not in _dirty
                and r3.startswith('ERR') and r4.startswith('ERR') and 'frozen' in r4)
        return ('save', good, ' | '.join((r0, r1, r2, r3, r4)))
    except Exception as e:
        return ('save', False, f'ERR {type(e).__name__}: {e}')
    finally:
        App.closeDocument(a.Name)
        if prev in App.listDocuments():
            App.setActiveDocument(prev)
        shutil.rmtree(tmp, ignore_errors=True)


def _lock_check():
    """The input lock: user events are swallowed while it is on, the kit's own events, the
    unlock button and Esc are not; the hold preference is restored."""
    if not App.GuiUp:
        return []
    import FreeCADGui as Gui
    from PySide import QtCore, QtGui

    import fdmkit
    p = App.ParamGet(fdmkit._PREF)
    old = p.GetInt('LockHold', fdmkit.LOCK_HOLD_S)
    out = []
    try:
        class Spont(QtGui.QKeyEvent):       # a synthetic event that claims to come from the window system
            def spontaneous(self):
                return True
        w = Gui.getMainWindow()
        menus = [a for a in w.menuBar().actions() if a.isEnabled()]
        key = lambda k: Spont(QtCore.QEvent.KeyPress, k, QtCore.Qt.NoModifier)
        r = run('lock(60)')
        lk = App._fdmkit_lock
        out.append(('lock_on', r.startswith('lock: during a call + 60 s') and lk.on
                    and not any(a.isEnabled() for a in menus), r))
        own = QtGui.QKeyEvent(QtCore.QEvent.KeyPress, QtCore.Qt.Key_A, QtCore.Qt.NoModifier)
        out.append(('lock_filter', lk.eventFilter(w, key(QtCore.Qt.Key_A)) is True
                    and lk.eventFilter(w, own) is False
                    and lk.eventFilter(lk.button, key(QtCore.Qt.Key_A)) is False
                    and lk.eventFilter(w, QtCore.QEvent(QtCore.QEvent.Shortcut)) is True, 'filter'))
        out.append(_lock_events(lk, w))
        esc = lk.eventFilter(w, key(QtCore.Qt.Key_Escape))
        out.append(('lock_esc', esc is True and not lk.on and all(a.isEnabled() for a in menus)
                    and lk.button is None, f'on {lk.on}'))
        r = run('lock(0)')
        out.append(('lock_call_only', 'only during a call' in r and not lk.on, r))
        r = run('lock(False)')
        run('1')
        out.append(('lock_off', r == 'lock: off' and not lk.on, r))
    except Exception as e:
        out.append(('lock', False, f'ERR {type(e).__name__}: {e}'))
    finally:
        p.SetInt('LockHold', old)
        lk = getattr(App, '_fdmkit_lock', None)
        if lk is not None:
            lk.depth = 0
            lk.release()
    return out


def _lock_events(lk, w):
    """Typing, a shortcut and a click sent the way Qt delivers the user's own (QtTest) reach
    nothing while the lock is on, and reach their widgets once it is lifted."""
    try:
        from PySide6 import QtCore, QtGui, QtWidgets
        from PySide6.QtTest import QTest
    except ImportError:
        return ('lock_events', True, 'no QtTest')
    hits = []
    sc = QtGui.QShortcut(QtGui.QKeySequence('Ctrl+Shift+F9'), w)
    sc.activated.connect(lambda: hits.append('shortcut'))
    edit, pb = QtWidgets.QLineEdit(w), QtWidgets.QPushButton('probe', w)
    pb.clicked.connect(lambda: hits.append('click'))
    edit.show()
    pb.show()

    def fire():
        del hits[:]
        edit.clear()
        QTest.keyClick(w, QtCore.Qt.Key_F9, QtCore.Qt.ControlModifier | QtCore.Qt.ShiftModifier)
        QTest.keyClicks(edit, 'abc')
        QTest.mouseClick(pb, QtCore.Qt.LeftButton)
        return list(hits), edit.text()
    try:
        was = lk.on
        locked = fire()
        lk.on = False               # the filter stays installed: only the events decide
        lk.parent() or QtWidgets.QApplication.instance().removeEventFilter(lk)
        free = fire()
        if was:
            QtWidgets.QApplication.instance().installEventFilter(lk)
        lk.on = was
        return ('lock_events', was and locked == ([], '') and 'click' in free[0] and free[1] == 'abc',     # the shortcut needs the active window
                f'locked {locked} free {free}')
    finally:
        for x in (sc, edit, pb):
            x.setParent(None)
            x.deleteLater()


def _xlink_check():
    """A saved cross-document link must store a relative path (27.1 20261103 writes absolute)."""
    import re
    import shutil
    import tempfile
    import zipfile
    tmp = tempfile.mkdtemp(prefix='fdmkit_xlink_')
    docs = []
    try:
        a = App.newDocument('fdmkit_xl_a', 'fdmkit_xl_a', True)
        docs.append(a.Name)
        s = a.addObject('Spreadsheet::Sheet', 'params')
        s.set('B1', '=5 mm')
        s.setAlias('B1', 'w')
        a.recompute()
        a.saveAs(os.path.join(tmp, 'xl_a.FCStd'))
        b = App.newDocument('fdmkit_xl_b', 'fdmkit_xl_b', True)
        docs.append(b.Name)
        b.saveAs(os.path.join(tmp, 'xl_b.FCStd'))
        t = b.addObject('Spreadsheet::Sheet', 'params')
        t.set('B1', f'={a.Name}#params.w * 2')
        b.recompute()
        b.save()
        z = zipfile.ZipFile(b.FileName)
        xml = z.read('Document.xml').decode()
        paths = sorted(set(re.findall(r'XLink file="([^"]+)"', xml)))
        good = paths == ['xl_a.FCStd'] and abs(t.get('B1').Value - 10) < 1e-9 and z.testzip() is None
        App.setActiveDocument(a.Name)       # the source: its alias is used only by the dependent
        r1, r2 = run('lint()'), run('reopen(True)')
        good = good and 'unused' not in r1 and r2.startswith('ERR') and 'linked from' in r2
        return ('xlink_relative', good, f'XLink paths {paths} | {r1} | {r2}')
    except Exception as e:
        return ('xlink_relative', False, f'ERR {e}')
    finally:
        for n in reversed(docs):
            if n in App.listDocuments():
                App.closeDocument(n)
        shutil.rmtree(tmp, ignore_errors=True)


def _server_texts():
    """DESCRIPTION and INSTRUCTIONS of fdmkit_mcp/server.py, parsed without importing it."""
    import ast
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    path = os.path.join(root, 'fdmkit_mcp', 'server.py')
    tree = ast.parse(open(path, encoding='utf-8').read())
    env, out = {}, {}
    for n in tree.body:
        if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name):
            try:
                env[n.targets[0].id] = eval(compile(ast.Expression(n.value), path, 'eval'), {}, dict(env))
            except Exception:
                pass
    for k in ('DESCRIPTION', 'INSTRUCTIONS'):
        out[k] = env.get(k, '')
    return out['DESCRIPTION'], out['INSTRUCTIONS']


def _undocumented():
    """Public calls missing from the MCP description (name there, signature there or in help()) or the README."""
    import re

    import fdmkit
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    desc = _server_texts()[0]
    sig = desc + '\n' + '\n'.join(fdmkit._HELP.values())
    readme = open(os.path.join(root, 'README.md'), encoding='utf-8').read()
    return [n for n in fdmkit.__all__ if not re.search(rf'\b{n}\b', desc)
            or not re.search(rf'\b{n}\(', sig) or f'`{n}(' not in readme]
