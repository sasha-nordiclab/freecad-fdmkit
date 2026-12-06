"""fdmkit: lean parametric PartDesign helpers for FDM and CNC (FreeCAD 27.1).

Entry point is run(expr): one call = one transaction, result = one line.
Lengths and angles take a number or an expression; bare names of params
aliases are rewritten to params.<name>. Every sketch helper adds its own
constraints and fails (rolling back) unless the sketch ends at DoF 0.
"""
import ast
import math
import os
import re
import time

import FreeCAD as App
import Part
import Sketcher

__version__ = '0.6.0'
__all__ = ['new', 'body', 'help', 'P', 'plane', 'midplane', 'sk', 'rect', 'circ', 'slot', 'arc_slot', 'poly',
           'fil', 'half', 'regions', 'remap', 'pad', 'pocket', 'hole', 'revolve', 'groove', 'linear', 'polar', 'circular',
           'path_pattern', 'point_pattern', 'mirror', 'move', 'defeature', 'thickness', 'chamfer', 'fillet',
           'variant', 'export',
           'dim', 'chk', 'why', 'tree', 'info', 'check', 'lint', 'case', 'sel', 'mass', 'reopen',
           'link_array', 'rigid_group', 'snapshot', 'snapshot_restore',
           'undo', 'save', 'use', 'lock', 'errors', 'selftest', 'focus', 'full', 'freeze', 'thaw',
           'freeze_all', 'thaw_all', 'i10g_video',
           'cnc', 'cnc_show', 'cnc_restore', 'cam_job', 'cam_slot', 'cam_sim', 'cam_del',
           'dim_add', 'dim_layout', 'dim_check']

V = App.Vector
C = Sketcher.Constraint
PARAMS = 'params'
_PREF = 'User parameter:BaseApp/Preferences/Mod/fdmkit'
_ORIGIN = {'XY': 'XY_Plane', 'XZ': 'XZ_Plane', 'YZ': 'YZ_Plane',
           'X': 'X_Axis', 'Y': 'Y_Axis', 'Z': 'Z_Axis'}
_POS = {0: 'edge', 1: 'start', 2: 'end', 3: 'center'}
_ID = re.compile(r'(?<![\w.])(?<!<<)([A-Za-z_]\w*)')   # not after '.', not inside <<Label>>


class FdmkitError(Exception):
    pass


# reload() re-executes this module: keep the class (submodules hold it) and the session state
FdmkitError = globals().setdefault('_FdmkitError', FdmkitError)


# ---------------------------------------------------------------- context
def _doc():
    d = App.ActiveDocument
    if d is None:
        raise FdmkitError('no document; new(name)')
    return d


def _bits(d):
    """Names of the shape Bodies of CAM tool bits."""
    return {o.BitBody.Name for o in d.Objects if getattr(o, 'BitBody', None) is not None}


def _active_body(d):
    """The GUI active Body of any 3D view of d (a CAM simulator or sheet tab may be in front)."""
    if not App.GuiUp:
        return None
    import FreeCADGui as Gui
    gd = Gui.getDocument(d.Name)
    views = [gd.ActiveView] if gd and gd.ActiveView else []
    try:
        views += list(gd.mdiViewsOfType('Gui::View3DInventor'))
    except Exception:
        pass
    for v in views:
        try:
            b = v.getActiveObject('pdbody')
            if b:
                return b
        except Exception:
            pass
    return None


def _body(d=None):
    """The active Body, else the last part Body (never a CAM tool bit's Body)."""
    d = d or _doc()
    b = _active_body(d)
    if b:
        return b
    bits = _bits(d)
    bodies = [o for o in d.Objects if o.TypeId == 'PartDesign::Body' and o.Name not in bits]
    if not bodies:
        raise FdmkitError('no Body; new(name)')
    return bodies[-1]


def _obj(x):
    if not isinstance(x, str):
        return x
    d = _doc()
    o = d.getObject(x) or next(iter(d.getObjectsByLabel(x)), None)
    if o is None:       # s = sk(...); poly(s, ...): helpers return their result line, 'name: OK ...'
        m = re.match(r'([A-Za-z_]\w*)(?:\.\w+)?: ', x)
        o = d.getObject(m[1]) if m else None
    if o is None:
        raise FdmkitError(f'{x}: not found in {d.Name}')
    return o


def _owner(o):
    """The Body that owns feature, sketch or datum o, else the active Body: a document opened
    as a link dependency has no 3D view, so its active Body cannot be switched."""
    b = o.getParentGeoFeatureGroup()
    return b if b is not None and b.TypeId == 'PartDesign::Body' else _body()


_BODY_KEY = re.compile(r'(.+)\.(XY|XZ|YZ)')


def _plane_ref(on, who):
    """(Body, plane) for 'XY' (the active Body), 'Box.XY' (that Body's origin plane) or a
    datum plane (the Body that owns it)."""
    m = _BODY_KEY.fullmatch(on) if isinstance(on, str) else None
    if on in _ORIGIN:
        b = _body()
        ref = _origin(b, on)
    elif m:
        b = _obj(m[1])
        if b.TypeId != 'PartDesign::Body':
            raise FdmkitError(f'{who}: {m[1]} is not a Body')
        ref = _origin(b, m[2])
    else:
        ref = _obj(on)
        b = _owner(ref)
    if ref.TypeId not in ('PartDesign::Plane', 'App::Plane'):
        raise FdmkitError(f'{who}: {on} is not a plane')
    return b, ref


def _free(name):
    d = _doc()
    if not re.fullmatch(r'[A-Za-z_]\w*', name):
        raise FdmkitError(f'{name}: not an identifier')
    if d.getObject(name) or d.getObjectsByLabel(name):
        raise FdmkitError(f'{name}: exists')


def _bad(o):
    return 'Invalid' in o.State or 'Error' in o.State


def _origin(b, key):
    role = _ORIGIN[key]
    return next(f for f in b.Origin.OriginFeatures if f.Role == role)


_SUB = re.compile(r'(.+)\.((?:Face|Edge|Vertex)\d+)')


def _ref(x, b=None):
    """(object, [sub]) for an origin key of the Body ('XY', 'Z'), an object name,
    or 'Feature.Face3' as sel() prints it."""
    if isinstance(x, tuple):
        return x
    if x in _ORIGIN:
        return _origin(b or _body(), x), ['']
    m = _SUB.fullmatch(x)
    if m:
        return _obj(m[1]), [m[2]]
    return _obj(x), ['']


# ---------------------------------------------------------------- params
def _sheet(create=True, d=None):
    """The params sheet: Name or Label 'params' in any case ('Params' in older files)."""
    d = d or _doc()
    s = d.getObject(PARAMS) or next(
        (o for o in d.Objects if o.TypeId == 'Spreadsheet::Sheet'
         and PARAMS in (o.Name.lower(), o.Label.lower())), None)
    if s is None and create:
        s = d.addObject('Spreadsheet::Sheet', PARAMS)
    return s


def _aliases(s):
    out = {}
    for c in s.getUsedCells():
        a = s.getAlias(c)
        if a:
            out[a] = c
    return out


def _expr(v):
    """Expression text for v with param aliases qualified as params.<name>."""
    d = App.ActiveDocument
    s = d and _sheet(False, d)
    text = str(v)
    if not s:
        return text
    return _ID.sub(lambda m: f'{s.Name}.{m[1]}' if s.getCellFromAlias(m[1]) is not None
                   and not re.match(r'\s*\(', text[m.end():]) else m[1], text)


def _val(o, v):
    if isinstance(v, (int, float)):
        return float(v)
    q = o.evalExpression(_expr(v))
    return float(getattr(q, 'Value', q))


def _num(v):
    return '%g' % round(float(getattr(v, 'Value', v)), 6)


def _cell(v):
    # en_DK uses a decimal comma, so numbers go in as formulas
    if isinstance(v, bool) or type(v) is int:
        return f'={int(v)!r}'
    if isinstance(v, (int, float)):     # numpy scalars print as np.float64(1.2)
        return f'={float(v)!r}'
    v = str(v).strip()
    return v if v.startswith('=') else '=' + v


def P(*names, **values):
    """P(wall=1.2, h2='wall*2') sets; P() lists; P('wall') reads."""
    s = _sheet(create=bool(values))
    if s is None:      # reading must not create a sheet (the wrong document may be active)
        if names:
            raise FdmkitError(f'P: no params sheet in {_doc().Name}')
        return 'P: '
    al = _aliases(s)
    unknown = [k for k in names if k not in al]
    if unknown:
        raise FdmkitError(f'P: no param {", ".join(unknown)}; P() lists them')
    d = _doc()
    before = {o.Name for o in _scope(d) if _bad(o)} if values else set()
    for k, v in values.items():
        cell = al.get(k)
        if cell is None:
            row = 1 + max([int(re.sub('[A-Z]+', '', c)) for c in s.getUsedCells()] or [0])
            cell = f'B{row}'
            s.set(f'A{row}', k)
            s.set(cell, _cell(v))
            try:
                s.setAlias(cell, k)
            except Exception:
                s.clear(f'A{row}')
                s.clear(cell)
                raise FdmkitError(f"P: '{k}' rejected by FreeCAD (unit token or invalid)") from None
            al[k] = cell
        else:
            s.set(cell, _cell(v))
    if values:
        _rc(d)
        if _bad(s):     # nothing propagates from an invalid sheet, also when it was invalid before
            raise FdmkitError(f'P: {s.Name}: {s.getStatusString()}')
        text = [k for k in values if isinstance(s.get(k), str)]
        if text:        # FreeCAD stores a formula it cannot parse as text and stays 'Up-to-date'
            raise FdmkitError('P: not a number or formula: ' + ', '.join(f'{k}={s.get(k)!r}' for k in text))
        bad = [o for o in _scope(d) if _bad(o) and o.Name not in before]
        if bad:
            raise FdmkitError('P: ' + '; '.join(f'{o.Name}: {o.getStatusString()}' for o in bad))
    keys = names or (values.keys() if values else al.keys())
    return 'P: ' + ' '.join(f'{k}={_pval(s, k)}' for k in keys)


def _pval(s, k):
    try:
        return _num(s.get(k))
    except Exception:       # text or an error value in the cell
        return repr(str(s.get(k)))


_XLINK_FILE = re.compile(r'(<XLink file=")([^"]+)(")')


def _xlink_relative(xml, doc_dir):
    """Document.xml text with absolute XLink file paths made relative to doc_dir."""
    from xml.sax.saxutils import escape, unescape
    ent = {'"': '&quot;'}

    def sub(m):
        path = unescape(m.group(2), {'&quot;': '"'})
        if not os.path.isabs(path):
            return m.group(0)
        rel = os.path.relpath(os.path.realpath(path), doc_dir)
        return m.group(1) + escape(rel, ent) + m.group(3)
    return _XLINK_FILE.sub(sub, xml)


def _fix_xlink_paths(fn):
    """Rewrite absolute XLink paths in a saved FCStd to relative ones; True if it changed.
    Only Document.xml is read; the other entries are copied as raw bytes, not recompressed."""
    import zipfile
    doc_dir = os.path.dirname(os.path.realpath(fn))
    tmp = fn + '.fdmkit-tmp'
    with zipfile.ZipFile(fn) as z:
        text = z.read('Document.xml').decode('utf-8')
        new = _xlink_relative(text, doc_dir)
        if new == text:
            return False
        data = new.encode('utf-8')
        try:
            _zip_replace_raw(z, fn, tmp, 'Document.xml', data)
        except Exception:       # zipfile internals changed: recompress everything instead
            with zipfile.ZipFile(tmp, 'w') as out:
                for info in z.infolist():
                    out.writestr(info, data if info.filename == 'Document.xml' else z.read(info.filename),
                                 compress_type=info.compress_type)
    os.replace(tmp, fn)
    return True


def _zip_replace_raw(z, fn, tmp, name, data):
    """Write archive z (file fn) to tmp with entry name replaced by data; every other entry
    keeps its compressed bytes (local header + data span copied as is)."""
    import zipfile
    infos = sorted(z.infolist(), key=lambda i: i.header_offset)
    ends = [i.header_offset for i in infos[1:]] + [z.start_dir]
    with open(fn, 'rb') as src, zipfile.ZipFile(tmp, 'w') as out:
        for info, end in zip(infos, ends):
            if info.filename == name:
                out.writestr(info, data, compress_type=info.compress_type)
                continue
            src.seek(info.header_offset)
            raw = src.read(end - info.header_offset)
            info.header_offset = out.fp.tell()
            out.fp.write(raw)
            out.filelist.append(info)
            out.NameToInfo[info.filename] = info
            out.start_dir = out.fp.tell()
            out._didModify = True


class _XLinkObserver:
    """Work around 27.1 weekly 20261103 (FreeCAD 24ea8589a): PropertyXLink::Save writes the
    linked document's absolute path, so projects break when moved or cloned. After each
    save the absolute XLink paths are rewritten relative to the saved file."""

    def slotFinishSaveDocument(self, doc, fn):
        try:    # any save of the document's own file (kit, user, reopen()) restarts the autosave clock
            if fn and doc.FileName and os.path.realpath(fn) == os.path.realpath(doc.FileName):
                _saved[doc.Name] = time.time()
                _dirty.discard(doc.Name)
        except Exception:
            pass
        try:
            if fn and fn.endswith('.FCStd') and _fix_xlink_paths(fn):
                App.Console.PrintLog(f'fdmkit: relative XLink paths in {fn}\n')
        except Exception as e:
            App.Console.PrintError(f'fdmkit: XLink path fix failed for {fn}: {e}\n')


# ---------------------------------------------------------------- help
_HELP = {
    'starts': """26.3 starts: pad/pocket/revolve/groove(...,start='profile'|'offset'|'reference',
offset=expr (revolve/groove: deg),reference='XY'|datum|(sk,(x,y))); pocket/groove/hole(...,operation='subtract'|'common')
Offset runs along the feature: pad +normal, pocket into the cut (pocket offset=-6 starts 6 above).
revolve/groove(...,project_axis=True (axis outside the sketch plane), type='angle'|'up_to_face'|
'up_to_first'|'up_to_last'(revolve)|'through'(groove), up_to=plane|'Feature.FaceN')
pad(sk,up_to=plane|datum|'Feature.FaceN'|'first'|'last') / pocket(sk,up_to=...|'first') end at that
face and follow it (no length to keep in step); reference= takes 'Feature.FaceN' too. Prefer a datum
or origin plane; a FaceN name only on a stable early feature (later edits can renumber faces).
midplane(name,a,b) datum midway between two planes/faces (bisector if not parallel)""",
    'regions': """Sketch regions (26.3 internals): pad/pocket/revolve/groove(...,at=(x,y)|[(x,y),...]) use
only the closed regions under those sketch-coord points, so one master sketch drives several
features; regions(sk) lists InternalFaceN, area, an inner point, holes, the features using it.
Pick by point, never by N; sel() of a region clicked in 3D prints its at=(x,y).
After a sketch edit lint() reports 'lost ?InternalFaceN' (the feature keeps a stale
shape); remap(feature,(x,y),...) re-picks the regions, remap(feature) = whole sketch.
lint() also reports regions no feature uses when the sketch's features all use picked
regions (a region selected in 3D before Pad pads only that region).""",
    'patterns': """linear(features,'X'|'Feature.EdgeN',count,step=|extent=,direction2=,count2=1,suppressed=[i|(i,j)])
one feature for a row or a grid (2x2 mount holes); step2/extent2 default to step/extent
polar(features,occurrences,axis='Z',angle=360,suppressed=(),reverse=False) indices are zero-based
circular(features,rings,radial,tangential,axis='Z',symmetry=1) concentric circles |
path_pattern(features,path,count=None,spacing=None,align=False) first instance = original |
point_pattern(features,points) at a sketch's points/circle centres or 'Feature.VertexN'; first = original.
Every pattern becomes the Body Tip; a pattern that changes nothing is an ERR.""",
    'dressup': """defeature(['Tip.Face7',...]) removes faces of the Body Tip and heals | thickness(faces,value,
mode='skin'|'recto_verso',join='arc'|'intersection',inward=True) shell; fails on complex solids
chamfer(edges,size,size2=None,angle=None,body=None) | fillet(edges,r,body=None) native dress-ups on
edges of the Body Tip. edges = 'all' | '|Z' straight edges along an axis | '>Z' / '<Z' edges in the
top / bottom plane of the bounding box (X, Y, Z of the Body) | (x,y,z) nearest edge |
'Feature.EdgeN' as sel() prints | a list of these. size2 = second leg, angle = deg from the first
face. A leg that reaches the next edge or eats a whole face is an ERR (OCC): keep it below
(19.99 for 20) or put the shape into the sketch (a gusset = triangle poly + pad(side='sym')).""",
    'variants': """variant(feature, name) = new Body 'name' that starts from the shape of a feature of
another Body (PartDesign Clone, 'name_base'): the shared features stay in the source, the variant
adds its own (sk('s','name.XY')); a source edit reaches every variant. Branch from the last shared
feature: keep what differs (hole pattern, slots) at the end of the source tree, move(feature, after).
The clone ignores the source Body's Placement (local coordinates; Assembly joints place both).
mirror('Body','YZ') mirrors the whole Body shape (model one half, TransformMode 'Whole shape').
export(path, *objs, tolerance=0.01) = .step/.stp, .stl or .3mf (absolute path) of Bodies or of
any feature = the part as it was at that point of its history; default the active Body; only
when the user asks for a file.""",
    'hole': """hole(sk,diameter,depth='through',thread_type=None,thread_size=None,model_thread=False,
cosmetic_thread=True,drill_point='flat'|'angled') blind floor flat at depth ('angled' adds a cone
below it); threaded: diameter = nominal (4 -> M4x0.7, tap drill set); reverse=True drills against
the sketch normal. hole('Feature.EdgeN'|(x,y,z)|[...],diameter,...) = re-drill existing holes from
their circular edges on the Tip, no sketch (variant halves of a split part: Ø clearance in one,
thread_type= in the other; the pitch stays in the one source sketch).""",
    'assembly': """link_array(source,'linear'|'polar'|'path'|'point',count,step,axis,angle,path,
points,into=assembly) = App::Link instances, joints attach to any | rigid_group(*links) joint |
snapshot(name) store/re-capture placements+visibility | snapshot_restore(name,solve=True)
mass(*objs,density=g/cm³) = V, m, CoG, principal I (materials' density unless 'Default')
LOCAL COORDINATES: for local source Bodies, check(*assembly_link_names) / case(name, value, *assembly_link_names)
check the assembled parts; plain check() would compare Bodies overlapping at their origins.
Migration procedure: skill/rules.md "Local part coordinates and assembly placement".""",
    'anim': """freeze_all() / thaw_all() = every non-link object (animations); then full().
i10g_video() = render the i10g Animation async (hidden links dropped); wait for ffmpeg.""",
    'drawing': """TechDraw: SVG export only (exportPageAsPdf crashes FreeCAD). Dimensions by
computation, never by looking at exports (rules.md "Dimension placement by computation"):
dim_add(page, view, name, kind, refs, fmt) = native dimension, refs view coords unscaled Y up
((x1,y1),(x2,y2)) or (r, x, y) for Diameter/Radius | dim_layout(page, inside=(), sides=None,
first=10, pitch=7, keepout=(), apply=True) = ISO lanes outside the view, inside labels to the
nearest clean spot, ends with dim_check | dim_check(page, keepout=()) = label vs labels, edges,
lines, views, frame, keepout; crossing dimension lines. keepout = title block (x0,y0,x1,y1 page mm).
Not in the run() namespace; import inside the call: from fdmkit import drawing; drawing.<call>(...)
drawing.view_layout(page, keepout=(), maxgap=25, attach=12, pad=1.5, apply=True) = place the part
views near the centre of the free field (frame minus title block, notes, keepout), equal gaps,
projection alignment kept; ends with dim_check; refresh the page one call before |
drawing.title_block(page, fields=6.2) = title block box (x0,y0,x1,y1 page mm, Y up) read from the
template SVG, None without texts |
drawing.sheet_fit(page, keepout=(), margin=0.5, max_shift=15, step=0.5, ppm=5, apply=True) = exact
ink check of the exported drawing against frame, title block, keepout; searches the smallest rigid
shift that clears them (apply moves all views); call page_sync one call before |
drawing.page_sync(page) = KeepUpdated on, dimensions/annotations/balloons touched, page recomputed;
call sheet_fit or export in the NEXT call, restore KeepUpdated=False yourself |
drawing.ink(page, ppm=5) = exact ink of the exported page (temp SVG, template stripped) as a numpy
bool array, row 0 = top; run page_sync one call before.""",
    'cnc': """CNC (metal, lathe + 4-axis mill, A = part Z; cutter Ø = 2 x params.CncCornerRadius or cutter=):
cnc(*bodies, skip=('Name',...), cutter=None, holes=False) = sharp inside corners without a floor the
cutter reaches (stick-out <= 6 Ø), fillets < cutter R, unreachable milled faces, slots < Ø or
deeper than 4 x width, lathe grooves < 0.5, holes L/D > 8, walls < 0.3; holes=True lists tap
drill / ISO 273 sizes | cnc_show() / cnc_restore() = faces of the last cnc() red / colours back.""",
    'cam': """CAM (native workbench): cam_job(name, body, stock=feature_before, azimuth=deg, cutter=Ø) =
one setup; azimuth = A-axis index (model + stock clones turned so that radial is +Z, the
simulator is 3-axis); name gets a 'Job' prefix | cam_slot(job, p1, p2, depth) = Slot op,
points in PART coordinates on the top surface | cam_sim(job) = CAM_SimulatorGL tab, Play
| cam_del(job) = CAM's own teardown.""",
}


def _topics():
    """'topic: call, call; ...' for every help topic."""
    out = []
    for t, x in _HELP.items():
        c = [n for n in dict.fromkeys(re.findall(r'([a-z_0-9]+)(?=[(/])', x)) if n in __all__]
        c += [f'drawing.{n}' for n in dict.fromkeys(re.findall(r'drawing\.(\w+)\(', x))]
        out.append(f"{t}: {', '.join(c)}")
    return '; '.join(out)


def help(topic=None):
    """Reference text of rarely used calls: help() lists the topics, help('cam') gives one."""
    if topic is None:
        return 'help topics: ' + _topics()
    if topic not in _HELP:
        raise FdmkitError(f'help: unknown topic {topic!r}; topics: {_topics()}')
    return _HELP[topic]


# ---------------------------------------------------------------- document
def _init(d):
    d.UndoMode = 1
    d.addObject('Spreadsheet::Sheet', PARAMS)
    b = d.addObject('PartDesign::Body', 'Body')
    d.recompute()
    return b


def new(name='Part', hidden=False):
    d = App.newDocument(name, name, hidden)
    b = _init(d)
    if App.GuiUp and not hidden:
        import FreeCADGui as Gui
        try:
            Gui.getDocument(d.Name).ActiveView.setActiveObject('pdbody', b)
        except Exception:
            pass
    return f'{d.Name}: OK'


def body(name):
    """New PartDesign Body in the open document, made the active Body of its 3D views."""
    _free(name)
    d = _doc()
    b = d.addObject('PartDesign::Body', name)
    d.recompute()
    return f'{name}: OK' + ('' if _activate(b) else ' (no 3D view: helpers use the last Body)')


def _activate(b):
    """Make b the active Body of every 3D view of its document; the number of views set."""
    n = 0
    if App.GuiUp:
        import FreeCADGui as Gui
        gd = Gui.getDocument(b.Document.Name)
        views = list(gd.mdiViewsOfType('Gui::View3DInventor')) if gd else []
        for v in views:       # the front tab may be a sheet or a CAM simulator: set it in every 3D view
            try:
                v.setActiveObject('pdbody', b)
                n += 1
            except Exception:
                pass
    return n


def variant(feature, name):
    """New Body `name` branching from a feature of another Body (PartDesign Clone): it starts
    from that feature's shape and follows every later edit of the source up to that feature.
    A Body name means its Tip. The variant's own features go after the clone `name_base`."""
    _free(name)
    _free(name + '_base')
    f = _obj(feature)
    if f.TypeId == 'PartDesign::Body':
        f = f.Tip
    src = f.getParentGeoFeatureGroup() if f is not None else None
    if f is None or src is None or src.TypeId != 'PartDesign::Body' or not f.isDerivedFrom('PartDesign::Feature'):
        raise FdmkitError(f'variant: {feature} is not a solid feature of a Body')
    if f.Shape.isNull():
        raise FdmkitError(f'variant: {f.Name} has no shape')
    d = f.Document
    b = d.addObject('PartDesign::Body', name)
    c = d.addObject('PartDesign::FeatureBase', name + '_base')     # what PartDesign_Clone makes
    c.BaseFeature = f
    c.Placement = f.Placement
    b.Group = [c]
    b.Tip = c
    _rc(d)
    sh = c.Shape
    if _bad(c) or sh.isNull() or abs(sh.Volume - f.Shape.Volume) > 1e-6:
        raise FdmkitError(f'{c.Name}: {c.getStatusString()}')
    _inherit_look(c, f)
    rest = [o.Name for o in src.Group[src.Group.index(f) + 1:] if o.isDerivedFrom('PartDesign::Feature')]
    tail = f'; not shared: {",".join(rest)}' if rest else ''
    return (f'{name}: OK from {src.Name}.{f.Name} ' + _shape(sh) + tail
            + ('' if _activate(b) else f" (no 3D view: sk(name, '{name}.XY'))"))


def plane(name, base='XY', offset=0):
    """Datum plane parallel to an origin plane or another datum plane."""
    _free(name)
    b, ref = _plane_ref(base, 'plane')
    pl = b.newObject('PartDesign::Plane', name)
    pl.AttachmentSupport = [(ref, '')]
    pl.MapMode = 'FlatFace'
    pl.AttachmentOffset = App.Placement(V(0, 0, _val(pl, offset)), App.Rotation())
    if isinstance(offset, str):
        pl.setExpression('.AttachmentOffset.Base.z', _expr(offset))
    _rc(pl.Document)
    if _bad(pl):
        raise FdmkitError(f'{name}: {pl.getStatusString()}')
    return f'{name}: OK z {_num(pl.Placement.Base.z)}'


def midplane(name, a, b):
    """Datum plane midway between two planes or planar faces (26.3 MidPlane attachment);
    non-parallel ones give the bisector through their intersection line."""
    _free(name)
    own = [_owner(_ref(x)[0]) for x in (a, b) if isinstance(x, tuple) or x not in _ORIGIN]
    body = own[0] if own else _body()
    pl = body.newObject('PartDesign::Plane', name)
    (oa, sa), (ob, sb) = _ref(a, body), _ref(b, body)
    pl.AttachmentSupport = [(oa, sa[0]), (ob, sb[0])]
    pl.MapMode = 'MidPlane'
    _rc(pl.Document)
    if _bad(pl):
        raise FdmkitError(f'{name}: {pl.getStatusString()}')
    p, n = pl.Placement.Base, pl.Placement.Rotation.multVec(V(0, 0, 1))
    return f'{name}: OK at ({_num(p.x)}, {_num(p.y)}, {_num(p.z)}) n({_num(n.x)}, {_num(n.y)}, {_num(n.z)})'


def sk(name, on='XY'):
    """Sketch on an origin plane or a datum plane (never on a face)."""
    _free(name)
    b, ref = _plane_ref(on, 'sk')
    s = b.newObject('Sketcher::SketchObject', name)
    s.AttachmentSupport = [(ref, '')]
    s.MapMode = 'FlatFace'
    _rc_later(s)
    several = sum(o.TypeId == 'PartDesign::Body' for o in s.Document.Objects) - len(_bits(s.Document)) > 1
    return f'{name}: OK on {on}' + (f' in {b.Name}' if several else '')


# ---------------------------------------------------------------- sketch
def _sk(x):
    s = _obj(x)
    if s.TypeId != 'Sketcher::SketchObject':
        raise FdmkitError(f'{s.Name}: not a sketch')
    return s


def _auto(s, prefix, name):
    used = {c.Name for c in s.Constraints if c.Name}
    if name:
        if any(u.startswith(name + '_') for u in used):
            raise FdmkitError(f'{name}: name used in {s.Name}')
        return name
    i = 1
    while any(u.startswith(f'{prefix}{i}_') for u in used):
        i += 1
    return f'{prefix}{i}'


def _dim(acc, cons, name, v):
    """Queue a named dimension (and its expression) in acc = ([constraints], [(name, expr)])."""
    cons.Name = name
    acc[0].append(cons)
    if isinstance(v, str):
        acc[1].append((name, _expr(v)))


def _commit(s, acc):
    """Add the queued constraints in ONE call: addConstraint(list) only appends, while every
    single addConstraint() solves the whole sketch (47 ms each on a 160-line sketch)."""
    s.addConstraint(acc[0])
    for name, e in acc[1]:
        s.setExpression('Constraints.' + name, e)


def _zero(v):
    return isinstance(v, (int, float)) and v == 0


def _place(s, acc, geo, pos, x, y, name):
    """Position constraints <name>_x / <name>_y; a numeric 0 pins the point to the axis instead
    (no named constraint: pass '0' or a param to keep a dimension that can be driven later)."""
    for v, axis, kind, suffix in ((x, -2, 'DistanceX', 'x'), (y, -1, 'DistanceY', 'y')):
        if _zero(v):
            acc[0].append(C('PointOnObject', geo, pos, axis))
        else:
            _dim(acc, C(kind, -1, 1, geo, pos, _val(s, v)), f'{name}_{suffix}', v)


def _cname(s, i1):
    c = s.Constraints[i1 - 1]  # solver lists are 1-based
    return f'{c.Name or "c%d" % (i1 - 1)}({c.Type})'


def _sk_issue(s):
    # DoF and the conflict lists are stored and survive a reopen; solving an up-to-date sketch
    # would only mark it Touched (recompute debt for the next call) and add an undo step
    if 'Touched' in s.State or 'Invalid' in s.State:
        s.solve()
    out = []
    for attr, tag in (('ConflictingConstraints', 'conflict'), ('RedundantConstraints', 'redundant'),
                      ('PartiallyRedundantConstraints', 'partial'), ('MalformedConstraints', 'malformed')):
        ids = list(getattr(s, attr, None) or [])
        if ids:
            out.append(tag + ' ' + ','.join(_cname(s, i) for i in ids))
    if s.DoF:
        if not s.getGeometryWithDependentParameters():
            s.solve()
        free = dict.fromkeys(f'g{g}.{_POS.get(p, p)}' for g, p in s.getGeometryWithDependentParameters())
        out.append(f'DoF {s.DoF} free ' + ' '.join(free))
    if _bad(s):
        out.append(s.getStatusString())
    return '; '.join(out)


def _sk_loose(s, overlaps=True):
    """Profile faults the solver does not report, as text: open ends, ends that meet without a
    coincident constraint (closed only until a dimension changes) and defining edges lying on
    each other. Construction geometry is skipped; an end held by point-on-object is a
    T-junction of a region sketch and counts as closed."""
    geo = [(i, g) for i, g in enumerate(s.Geometry) if not s.getConstruction(i)]
    ends = [(i, p, pt) for i, g in geo if hasattr(g, 'StartPoint')
            for p, pt in ((1, g.StartPoint), (2, g.EndPoint)) if g.StartPoint.distanceToPoint(g.EndPoint) > 1e-7]
    tied, held = set(), set()
    for c in s.Constraints:
        if c.Type in ('Coincident', 'Tangent', 'Perpendicular') and c.FirstPos in (1, 2) and c.SecondPos in (1, 2):
            tied |= {(c.First, int(c.FirstPos)), (c.Second, int(c.SecondPos))}
        elif c.Type == 'PointOnObject' and c.FirstPos in (1, 2):
            held.add((c.First, int(c.FirstPos)))
    at = lambda pt: f'({pt.x:.4g}, {pt.y:.4g})'
    out, seen = [], set()
    for i, p, pt in ends:
        if (i, p) in tied or (i, p) in held or (i, p) in seen:
            continue
        near = [(j, q) for j, q, o in ends if (j, q) != (i, p) and o.distanceToPoint(pt) < 1e-6]
        if not near:
            out.append(f'open end g{i}.{_POS[p]} {at(pt)}')
        else:
            seen |= {x for x in near if x not in tied}
            out.append(f'g{i}.{_POS[p]} meets ' + ','.join(f'g{j}.{_POS[q]}' for j, q in near)
                       + f' at {at(pt)} without coincident')
    if overlaps:
        lines = [(i, g) for i, g in geo if isinstance(g, Part.LineSegment)]
        for n, (i, a) in enumerate(lines):
            u = a.EndPoint - a.StartPoint
            ln = u.Length
            if ln < 1e-9:
                continue
            for j, b in lines[n + 1:]:
                t = [(q - a.StartPoint).dot(u) / ln for q in (b.StartPoint, b.EndPoint)]
                off = [((q - a.StartPoint).cross(u)).Length / ln for q in (b.StartPoint, b.EndPoint)]
                if max(off) < 1e-6 and min(max(t), ln) - max(min(t), 0) > 1e-6:
                    out.append(f'g{j} lies on g{i}')
        rounds = [(i, g) for i, g in geo if isinstance(g, Part.Circle)]
        for n, (i, a) in enumerate(rounds):
            out += [f'g{j} lies on g{i}' for j, b in rounds[n + 1:]
                    if a.Center.distanceToPoint(b.Center) < 1e-6 and abs(a.Radius - b.Radius) < 1e-6]
    return '; '.join(out)


def _sk_clash(s):
    """Conflicting, redundant or malformed constraints after a solve."""
    return any(getattr(s, a, None) for a in ('ConflictingConstraints', 'RedundantConstraints',
                                              'PartiallyRedundantConstraints', 'MalformedConstraints'))


# Consecutive sketch statements of one run() batch share ONE document recompute: each would
# otherwise recompute the Body, its links and joints and re-solve the Assembly (see _run).
_lazy = {'on': False, 'docs': set(), 'sketches': set()}
_LAZY_CALLS = ('sk', 'rect', 'circ', 'slot', 'arc_slot', 'poly', 'fil')


def _rc_later(s):
    d = s.Document
    if _lazy['on']:
        _lazy['docs'].add(d.Name)
        _lazy['sketches'].add((d.Name, s.Name))
    else:
        _rc(d)


def _rc_flush():
    """Run the recomputes that sketch statements left for later; a sketch they leave in error
    (lost attachment) fails the batch as it would have failed its own statement."""
    names, _lazy['docs'] = _lazy['docs'], set()
    sketches, _lazy['sketches'] = _lazy['sketches'], set()
    for n in names:
        if n in App.listDocuments():
            _rc(App.getDocument(n))
    for dn, sn in sorted(sketches):
        o = App.getDocument(dn).getObject(sn) if dn in App.listDocuments() else None
        if o is not None and _bad(o):
            raise FdmkitError(f'{sn}: {o.getStatusString()}')


def _literal(node):
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        node = node.operand
    if isinstance(node, (ast.Tuple, ast.List)):
        return all(_literal(e) for e in node.elts)
    return isinstance(node, ast.Constant)


def _lazy_call(node):
    """True for a statement like rect('s', 'w', 5): a sketch helper with literal arguments only,
    which neither reads nor needs the recomputed model."""
    c = node.value if isinstance(node, ast.Expr) else None
    return (isinstance(c, ast.Call) and isinstance(c.func, ast.Name) and c.func.id in _LAZY_CALLS
            and all(_literal(a) for a in c.args) and all(k.arg and _literal(k.value) for k in c.keywords))


def _sk_done(s, label):
    _rc_later(s)
    err = _sk_issue(s)      # solves the Touched sketch itself
    if err:
        raise FdmkitError(f'{s.Name}.{label}: {err}')
    return f'{s.Name}.{label}: DoF 0'


def rect(sketch, w, h, x=0, y=0, at='c', name=None):
    """Rectangle w x h; (x, y) is its centre (at='c') or bottom-left corner (at='bl')."""
    if at not in ('c', 'bl'):
        raise FdmkitError(f"rect: at={at!r}: expected 'c' or 'bl'")
    s = _sk(sketch)
    n = _auto(s, 'r', name)
    W, H, X, Y = (_val(s, v) for v in (w, h, x, y))
    if W <= 0 or H <= 0:
        raise FdmkitError(f'rect: size {W:g} x {H:g} must be > 0')
    x0, y0 = (X - W / 2, Y - H / 2) if at == 'c' else (X, Y)
    p = [V(x0, y0, 0), V(x0 + W, y0, 0), V(x0 + W, y0 + H, 0), V(x0, y0 + H, 0)]
    g = list(s.addGeometry([Part.LineSegment(p[i], p[(i + 1) % 4]) for i in range(4)]))
    acc = ([C('Coincident', g[i], 2, g[(i + 1) % 4], 1) for i in range(4)]
           + [C('Horizontal', g[0]), C('Horizontal', g[2]), C('Vertical', g[1]), C('Vertical', g[3])], [])
    _dim(acc, C('DistanceX', g[0], 1, g[0], 2, W), n + '_w', w)
    _dim(acc, C('DistanceY', g[1], 1, g[1], 2, H), n + '_h', h)
    if at == 'c':
        cp = s.addGeometry(Part.Point(V(X, Y, 0)), True)
        acc[0].append(C('Symmetric', g[0], 1, g[2], 1, cp, 1))
        _place(s, acc, cp, 1, x, y, n)
    else:
        _place(s, acc, g[0], 1, x, y, n)
    _commit(s, acc)
    return _sk_done(s, n)


def circ(sketch, d, x=0, y=0, name=None):
    s = _sk(sketch)
    if _val(s, d) <= 0:
        raise FdmkitError(f'circ: diameter {d} must be > 0')
    n = _auto(s, 'c', name)
    g = s.addGeometry(Part.Circle(V(_val(s, x), _val(s, y), 0), V(0, 0, 1), _val(s, d) / 2))
    acc = ([], [])
    _dim(acc, C('Diameter', g, _val(s, d)), n + '_d', d)
    _place(s, acc, g, 3, x, y, n)
    _commit(s, acc)
    return _sk_done(s, n)


def slot(sketch, length, width, x=0, y=0, angle=0, name=None):
    """Slot with overall length and width, centred at (x, y), angle in degrees."""
    s = _sk(sketch)
    n = _auto(s, 's', name)
    L, W, X, Y, A = (_val(s, v) for v in (length, width, x, y, angle))
    t = math.radians(A)
    u = V(math.cos(t), math.sin(t), 0)
    c1, c2 = V(X, Y, 0) - u * ((L - W) / 2), V(X, Y, 0) + u * ((L - W) / 2)
    z = V(0, 0, 1)
    a1 = s.addGeometry(Part.ArcOfCircle(Part.Circle(c1, z, W / 2), t + math.pi / 2, t + 3 * math.pi / 2))
    a2 = s.addGeometry(Part.ArcOfCircle(Part.Circle(c2, z, W / 2), t - math.pi / 2, t + math.pi / 2))
    l1 = s.addGeometry(Part.LineSegment(s.Geometry[a1].EndPoint, s.Geometry[a2].StartPoint))
    l2 = s.addGeometry(Part.LineSegment(s.Geometry[a2].EndPoint, s.Geometry[a1].StartPoint))
    cp = s.addGeometry(Part.Point(V(X, Y, 0)), True)
    acc = ([C('Tangent', a1, 2, l1, 1), C('Tangent', l1, 2, a2, 1),
            C('Tangent', a2, 2, l2, 1), C('Tangent', l2, 2, a1, 1),
            C('Equal', a1, a2), C('Symmetric', a1, 3, a2, 3, cp, 1)], [])
    _dim(acc, C('Diameter', a1, W), n + '_w', width)
    span = L - W if not isinstance(length, str) and not isinstance(width, str) \
        else f'({length}) - ({width})'
    _dim(acc, C('Distance', a1, 3, a2, 3, L - W), n + '_l', span)
    if _zero(angle):
        acc[0].append(C('Horizontal', l1))
    else:
        _dim(acc, C('Angle', l1, t), n + '_a', f'({angle}) * 1 deg' if isinstance(angle, str) else angle)
    _place(s, acc, cp, 1, x, y, n)
    _commit(s, acc)
    return _sk_done(s, n)


def arc_slot(sketch, radius, angle, width, x=0, y=0, start=0, name=None):
    """Curved slot (angular adjustment): centre line an arc of `radius` about (x, y), from
    `start` deg (off the sketch H axis) over `angle` deg counter-clockwise, round ends, `width` wide.
    Dimensions <name>_r, _a, _w and _s (start, when not 0)."""
    s = _sk(sketch)
    n = _auto(s, 'a', name)
    R, A, W, X, Y, S = (_val(s, v) for v in (radius, angle, width, x, y, start))
    if not (0 < W < 2 * R and 0 < A and A * math.pi / 180 * R + W < 2 * math.pi * R):
        raise FdmkitError(f'arc_slot: need 0 < width {W:g} < 2 x radius {R:g} and ends that do not meet '
                          f'(angle {A:g})')
    t0, t1 = math.radians(S), math.radians(S + A)
    c, z = V(X, Y, 0), V(0, 0, 1)
    p0, p1 = (c + V(math.cos(t), math.sin(t), 0) * R for t in (t0, t1))
    outer, inner, cap1, cap0 = s.addGeometry(
        [Part.ArcOfCircle(Part.Circle(c, z, R + W / 2), t0, t1),
         Part.ArcOfCircle(Part.Circle(c, z, R - W / 2), t0, t1),
         Part.ArcOfCircle(Part.Circle(p1, z, W / 2), t1, t1 + math.pi),
         Part.ArcOfCircle(Part.Circle(p0, z, W / 2), t0 + math.pi, t0 + 2 * math.pi)])
    l0, l1 = s.addGeometry([Part.LineSegment(c, p0), Part.LineSegment(c, p1)], True)
    acc = ([C('Coincident', outer, 3, inner, 3),
            C('Tangent', outer, 2, cap1, 1), C('Tangent', cap1, 2, inner, 2),
            C('Tangent', inner, 1, cap0, 1), C('Tangent', cap0, 2, outer, 1),
            C('Coincident', l0, 1, outer, 3), C('Coincident', l0, 2, cap0, 3),
            C('Coincident', l1, 1, outer, 3), C('Coincident', l1, 2, cap1, 3)], [])
    deg = lambda v: f'({v}) * 1 deg' if isinstance(v, str) else v
    _dim(acc, C('Distance', l0, R), n + '_r', radius)
    _dim(acc, C('Diameter', cap0, W), n + '_w', width)
    _dim(acc, C('Angle', l0, 1, l1, 1, t1 - t0), n + '_a', deg(angle))
    if _zero(start):
        acc[0].append(C('Horizontal', l0))
    else:
        _dim(acc, C('Angle', l0, t0), n + '_s', deg(start))
    _place(s, acc, outer, 3, x, y, n)
    _commit(s, acc)
    return _sk_done(s, n)


def poly(sketch, pts, name=None):
    """Closed polygon; every vertex is dimensioned from the sketch origin."""
    s = _sk(sketch)
    n = _auto(s, 'p', name)
    vs = [V(_val(s, a), _val(s, b), 0) for a, b in pts]
    k = len(vs)
    if k < 3 or any((vs[i] - vs[(i + 1) % k]).Length < 1e-6 for i in range(k)):
        raise FdmkitError(f'poly: needs >= 3 distinct consecutive points, got {k}')
    g = list(s.addGeometry([Part.LineSegment(vs[i], vs[(i + 1) % k]) for i in range(k)]))
    acc = ([C('Coincident', g[i], 2, g[(i + 1) % k], 1) for i in range(k)], [])
    for i, (a, b) in enumerate(pts):
        _place(s, acc, g[i], 1, a, b, f'{n}_{i}')
    _commit(s, acc)
    return _sk_done(s, n)


def fil(sketch, at, r, name=None):
    """Sketch fillet of radius r at the line corner nearest to point at=(x, y)."""
    s = _sk(sketch)
    n = _auto(s, 'f', name)
    px, py = (_val(s, v) for v in at)
    best = None
    for gi, g in enumerate(s.Geometry):
        if s.getConstruction(gi) or not isinstance(g, Part.LineSegment):
            continue
        for pos, pt in ((1, g.StartPoint), (2, g.EndPoint)):
            dd = (pt.x - px) ** 2 + (pt.y - py) ** 2
            if best is None or dd < best[0]:
                best = (dd, gi, pos)
    if best is None or best[0] > 1e-4:
        raise FdmkitError(f'fil: no corner at {at}')
    n0 = s.GeometryCount
    s.fillet(best[1], best[2], _val(s, r), True, True)
    arc = next(i for i in range(n0, s.GeometryCount) if isinstance(s.Geometry[i], Part.ArcOfCircle))
    acc = ([], [])
    _dim(acc, C('Radius', arc, _val(s, r)), n + '_r', r)
    _commit(s, acc)
    return _sk_done(s, n)


def dim(sketch, cname, value):
    """Change a named constraint: number = fixed value, string = expression."""
    s = _sk(sketch)
    i = next((i for i, c in enumerate(s.Constraints) if c.Name == cname), None)
    if i is None:
        raise FdmkitError(f'{s.Name}: no constraint {cname}')
    if isinstance(value, str):
        s.setExpression('Constraints.' + cname, _expr(value))
    else:
        s.setExpression('Constraints.' + cname, None)
        s.setDatum(i, App.Units.Quantity(f'{float(value)} deg') if s.Constraints[i].Type == 'Angle'
                   else float(value))
    _rc(s.Document)
    b = s.getParentGeoFeatureGroup()
    if b is None or b.TypeId != 'PartDesign::Body' or b.Tip is None:
        err = _sk_issue(s)        # no solid yet: the sketch is all there is to check
        if err:
            raise FdmkitError(f'{s.Name}: {err}')
        return f'{s.Name}.{cname}: OK DoF 0'
    r = chk(b)
    if r.startswith('ERR'):
        raise FdmkitError(r[4:])
    return f'{s.Name}.{cname}: ' + r


_EPS = 1e-6


def _ends(g):
    """{pos: point} of the endpoints (1, 2) and centre (3) of a sketch geometry."""
    if isinstance(g, Part.Point):
        return {1: V(g.X, g.Y, 0)}
    out = {}
    if hasattr(g, 'StartPoint'):
        out[1], out[2] = g.StartPoint, g.EndPoint
    if hasattr(g, 'Center'):
        out[3] = g.Center
    return out


def _side(g):
    """-1 below the H axis, 1 above or on it, 0 crossing it (endpoints on both sides)."""
    e = _ends(g)
    if isinstance(g, Part.Circle):
        c, r = g.Center.y, g.Radius
        return 0 if abs(c) < r - _EPS else (-1 if c < 0 else 1)
    ys = [e[p].y for p in (1, 2) if p in e] or [e[1].y]
    if min(ys) < -_EPS and max(ys) > _EPS:
        return 0
    return -1 if min(ys) < -_EPS else 1      # touching the axis from below counts as below


def _axis_cut(g):
    """Point where a crossing line or arc meets y = 0."""
    if isinstance(g, Part.LineSegment):
        a, b = g.StartPoint, g.EndPoint
        t = a.y / (a.y - b.y)
        return V(a.x + t * (b.x - a.x), 0, 0)
    c, r = g.Center, g.Radius
    a0 = math.asin(max(-1.0, min(1.0, -c.y / r)))
    for a in (a0, math.pi - a0, a0 + 2 * math.pi, math.pi - a0 + 2 * math.pi, a0 - 2 * math.pi):
        if g.FirstParameter - _EPS <= a <= g.LastParameter + _EPS:
            return V(c.x + r * math.cos(a), 0, 0)
    raise FdmkitError('half: arc does not cross the axis')


def _find_geo(s, kind, pts, r=None):
    """Index of a non-deleted geometry of this kind whose key points equal pts (any order)."""
    for i, g in enumerate(s.Geometry):
        if type(g).__name__ != kind or (r is not None and abs(getattr(g, 'Radius', 0) - r) > 1e-6):
            continue
        e = _ends(g)
        if len(e) == len(pts) and all(any((e[p] - q).Length < 1e-6 for p in e) for q in pts.values()):
            return i
    return None


def half(sketch):
    """Cut a sketch that is symmetric about its H axis down to the y >= 0 half, in place.
    Kept geometry keeps its index, names and expressions; the cut is closed along the axis.
    Lost dimensions are restored from their mirror images, and the sketch must end at DoF 0."""
    s = _sk(sketch)
    face = lambda: Part.makeFace(s.Shape, 'Part::FaceMakerBullseye').Area
    area0 = face()
    geo = list(s.Geometry)
    side = {i: _side(g) for i, g in enumerate(geo)}
    low = [i for i, k in side.items() if k < 0]
    cross = [i for i, k in side.items() if k == 0]
    if not low:
        raise FdmkitError(f'{s.Name}: nothing below the H axis')
    if any(not hasattr(geo[i], 'StartPoint') for i in cross):
        raise FdmkitError(f'{s.Name}: a full circle crosses the H axis; draw it as two arcs')
    # points where a kept edge meets a deleted one on the axis (diamond and hexagon tips)
    tips = []
    for i in low:
        for p, q in _ends(geo[i]).items():
            if p != 3 and abs(q.y) < _EPS:
                for j, g in enumerate(geo):
                    if side[j] > 0:
                        tips += [(q.x, j, pj) for pj, qj in _ends(g).items() if pj != 3 and (qj - q).Length < _EPS]
    # outline of each geometry: connected by coincidences (a width must belong to the same outline)
    link = {i: {i} for i in range(len(geo))}
    for c in s.Constraints:
        if c.Type == 'Coincident' and c.First >= 0 and c.Second >= 0:
            u = link[c.First] | link[c.Second]
            for i in u:
                link[i] = u
    exprs = {p[len('.Constraints.'):]: e for p, e in s.ExpressionEngine if p.startswith('.Constraints.')}
    # mirror image (above the axis) of every geometry below it, by key points
    mirror = {}
    for i in low:
        g = geo[i]
        pts = {p: V(q.x, -q.y, 0) for p, q in _ends(g).items()}
        mirror[i] = (type(g).__name__, pts, getattr(g, 'Radius', None))
    lost = []
    for c in s.Constraints:
        refs = [(c.First, c.FirstPos), (c.Second, c.SecondPos), (c.Third, c.ThirdPos)]
        if any(gi in mirror for gi, _ in refs):
            lost.append((c, refs, exprs.get(c.Name)))
    # crossing geometry: drop what holds its lower end (except x), then pull that end onto the axis
    ends = []
    crossing_dims = []
    for i in cross:
        g = geo[i]
        pos = 1 if g.StartPoint.y < 0 else 2
        cut = _axis_cut(g)
        drop = []
        for ci, c in enumerate(s.Constraints):
            on = (c.First, c.FirstPos) == (i, pos) or (c.Second, c.SecondPos) == (i, pos)
            if on and not (c.Type == 'DistanceX' and c.First == -1):
                if (c.Type in ('DistanceY', 'Distance') and c.First == i and c.Second == i
                        and {c.FirstPos, c.SecondPos} == {1, 2}
                        and abs(g.StartPoint.y + g.EndPoint.y) < _EPS):
                    crossing_dims.append((i, c.Type, c.FirstPos, c.SecondPos,
                                          c.Value, c.Name, exprs.get(c.Name)))
                drop.append(ci)
        for ci in sorted(drop, reverse=True):
            n = s.Constraints[ci].Name
            if n:
                s.setExpression('Constraints.' + n, None)
            s.delConstraint(ci)
        ends.append((i, pos, cut))
    for c, refs, e in lost:
        if c.Name and e:
            s.setExpression('Constraints.' + c.Name, None)
    keep = {i: (type(geo[i]).__name__, _ends(geo[i]), getattr(geo[i], 'Radius', None)) for i in cross}
    s.delGeometries(sorted(low))
    alive = {c.Name for c in s.Constraints if c.Name}
    for c, refs, e in lost:     # a constraint moved to a kept coincident point keeps name and value
        if c.Name and e and c.Name in alive:
            s.setExpression('Constraints.' + c.Name, e)
    new = {}
    for i, (kind, pts, r) in keep.items():
        new[i] = _find_geo(s, kind, pts, r)
    pts_on = []
    for i, pos, cut in ends:
        gi = new[i]
        s.addConstraint(C('PointOnObject', gi, pos, -1))
        pts_on.append((cut.x, gi, pos))
    for x, j, pj in dict.fromkeys(tips):
        pts_on.append((x, j - sum(1 for k in low if k < j), pj))
    pts_on.sort()
    if len(pts_on) % 2:
        raise FdmkitError(f'{s.Name}: odd number of axis cuts')
    pairs = list(zip(pts_on[::2], pts_on[1::2]))
    for (xa, ga, pa), (xb, gb, pb) in pairs:
        ln = s.addGeometry(Part.LineSegment(V(xa, 0, 0), V(xb, 0, 0)))
        s.addConstraint([C('Coincident', ln, 1, ga, pa), C('Coincident', ln, 2, gb, pb)])
    # restore dimensions that only the lower half carried, on their mirror images
    s.solve()
    for i, _, _ in ends:
        g = geo[i]  # direction from the uncut geometry: the solver may have tilted it
        if not s.DoF or not isinstance(g, Part.LineSegment):
            continue
        d = g.EndPoint - g.StartPoint
        kind = 'Vertical' if abs(d.x) < _EPS else 'Horizontal' if abs(d.y) < _EPS else None
        if kind:
            dof = s.DoF
            k = s.addConstraint(C(kind, new[i]))
            s.solve()
            if s.DoF >= dof or _sk_clash(s):
                s.delConstraint(k)
                s.solve()
    for c, refs, e in lost:
        if not s.DoF:
            break
        if c.Type not in ('Radius', 'Diameter', 'DistanceX', 'DistanceY', 'Distance', 'Equal',
                          'Horizontal', 'Vertical'):
            continue
        args = []
        if c.Type == 'Equal' and c.First in mirror and c.Second in mirror:
            continue
        for gi, pos in refs:
            if gi is None or gi == -2000:
                continue
            if gi in mirror:
                kind, pts, r = mirror[gi]
                ni = _find_geo(s, kind, pts, r)
                if ni is None:
                    break
                npos = pos
                if pos in (1, 2):       # the mirror image may run the other way
                    q = pts[pos]
                    e2 = _ends(s.Geometry[ni])
                    npos = next(p for p in e2 if p != 3 and (e2[p] - q).Length < 1e-6)
                args.append((ni, npos))
            else:
                args.append((gi - sum(1 for j in low if j < gi) if gi >= 0 else gi, pos))
        else:
            sign = -1 if c.Type == 'DistanceY' else 1
            flat = [x for a in args for x in a]
            if c.Type in ('Horizontal', 'Vertical'):
                if len(args) != 1:
                    continue
                cons = C(c.Type, flat[0])
            elif c.Type in ('Radius', 'Diameter'):
                cons = C(c.Type, flat[0], c.Value)
            elif c.Type == 'Equal':
                cons = C('Equal', flat[0], flat[2])
            else:
                cons = C(c.Type, *flat, sign * c.Value)
            dof = s.DoF
            k = s.addConstraint(cons)
            s.solve()
            if s.DoF >= dof or _sk_clash(s):
                s.delConstraint(k)
                s.solve()
                continue
            if c.Name:
                s.renameConstraint(k, c.Name)
                if e:
                    s.setExpression('Constraints.' + c.Name, e if sign > 0 else f'-({e})')
    for i in cross:     # an arc centred on the axis keeps its centre there (its mirror held it)
        g = geo[i]
        if not s.DoF or not hasattr(g, 'Center') or abs(g.Center.y) > _EPS:
            continue
        dof = s.DoF
        k = s.addConstraint(C('PointOnObject', new[i], 3, -1))
        s.solve()
        if s.DoF >= dof or _sk_clash(s):
            s.delConstraint(k)
            s.solve()
    for old, kind, p1, p2, value, cname, e in crossing_dims:
        if not s.DoF:
            break
        dof = s.DoF
        k = s.addConstraint(C(kind, new[old], p1, new[old], p2, value / 2))
        s.solve()
        if s.DoF >= dof or _sk_clash(s):
            s.delConstraint(k)
            s.solve()
            continue
        if cname:
            s.renameConstraint(k, cname)
            if e:
                s.setExpression('Constraints.' + cname, f'({e}) / 2')
    plain = []
    for (xa, ga, pa), (xb, gb, pb) in pairs:
        if not s.DoF:
            break
        for ci, g in enumerate(s.Geometry):
            if not isinstance(g, Part.Point) or not s.getConstruction(ci):
                continue
            if abs(g.X - (xa + xb) / 2) > _EPS or abs(g.Y) > _EPS:
                continue
            dof = s.DoF
            k = s.addConstraint(C('DistanceX', ci, 1, gb, pb, xb - g.X))
            s.solve()
            if s.DoF >= dof or _sk_clash(s):
                s.delConstraint(k)
                s.solve()
            else:
                cname = f'half_{len(s.Constraints)}_center'
                s.renameConstraint(k, cname)
                outline = link.get(_orig(gb, low), set())
                widths = [c for c in s.Constraints if c.Type == 'DistanceX' and c.Name and c.Value > 0
                          and abs(c.Value - (xb - xa)) < _EPS and _orig(c.First, low) in outline]
                if widths:
                    s.setExpression('Constraints.' + cname,
                                    f'Constraints.{widths[0].Name} / 2')
                else:
                    plain.append(cname)
                break
    r = _sk_done(s, 'half')
    area1 = face()
    if abs(2 * area1 - area0) > 1e-3 * area0:
        raise FdmkitError(f'{s.Name}: half area {area1:.2f} != {area0:.2f} / 2')
    warn = f'; WARN {", ".join(plain)} plain numbers (no width of that outline): drive them' if plain else ''
    return r + f', area {area0:.1f} -> {area1:.1f}' + warn


def _orig(gi, low):
    """Index before the lower geometries were deleted, of index gi after it."""
    for j in sorted(low):
        if j <= gi:
            gi += 1
    return gi


# ---------------------------------------------------------------- sketch regions
def _faces_of(s):
    """Closed regions of a sketch (26.3 internal faces, sketch-local), MakeInternals on."""
    _need(s, 'MakeInternals', 'InternalShape')
    if not s.MakeInternals:
        s.MakeInternals = True
        s.recompute()
    return s.InternalShape.Faces


def _inner_point(f):
    """A point inside face f: the centre of mass, else the centre of its largest triangle."""
    c = f.CenterOfMass
    if f.isInside(c, 1e-6, True):
        return c
    pts, tris = f.tessellate(0.1)
    area = lambda t: (pts[t[1]] - pts[t[0]]).cross(pts[t[2]] - pts[t[0]]).Length
    t = max(tris, key=area)
    return (pts[t[0]] + pts[t[1]] + pts[t[2]]) / 3


def _region_names(s, at):
    """InternalFaceN of sketch s for each (x, y) point in sketch coordinates."""
    if isinstance(at, (tuple, list)) and len(at) == 2 and not isinstance(at[0], (tuple, list)):
        at = [at]
    faces = _faces_of(s)
    names = []
    for x, y in at:
        p = V(_val(s, x), _val(s, y), 0)
        hit = [i for i, f in enumerate(faces) if f.isInside(p, 1e-6, True)]
        if len(hit) != 1:
            raise FdmkitError(f'{s.Name}: ({_num(p.x)}, {_num(p.y)}) is '
                              + ('outside every region' if not hit else 'on a region boundary')
                              + f'; regions("{s.Name}") lists inner points')
        n = f'InternalFace{hit[0] + 1}'
        if abs(s.getSubObject(n).Area - faces[hit[0]].Area) > 1e-6:
            raise FdmkitError(f'{s.Name}: {n} does not match region {hit[0]}')
        names.append(n)
    return list(dict.fromkeys(names))


def _at(p):
    return f'({_num(p.x)}, {_num(p.y)})'


def _region_users(d):
    """{sketch Name: [(feature, region indices or None = whole sketch)]} of the features
    whose Profile is a sketch; lost '?InternalFaceN' references count for nothing."""
    out = {}
    for o in d.Objects:
        pr = getattr(o, 'Profile', None) if 'Profile' in o.PropertiesList else None
        if not pr or getattr(pr[0], 'TypeId', '') != 'Sketcher::SketchObject':
            continue
        subs = [x for x in (pr[1] or []) if x]
        idx = {int(m[1]) - 1 for x in subs if (m := re.fullmatch(r'InternalFace(\d+)', x))}
        out.setdefault(pr[0].Name, []).append((o, idx if subs else None))
    return out


def _forgotten_regions(s, users):
    """Inner points of the regions of s that no feature uses, when every user picks regions
    (a region selected in 3D before Pad makes the Pad use only that region). A region that
    fills a hole of a used region is that hole, as in a whole-sketch pad."""
    if not users or any(idx is None for _, idx in users) or not getattr(s, 'MakeInternals', False):
        return []
    faces = s.InternalShape.Faces
    used = {i for _, idx in users for i in idx if i < len(faces)}
    out = []
    for i, f in enumerate(faces):
        if i in used:
            continue
        p, a = _inner_point(f), Part.Face(f.OuterWire).Area
        if not any(abs(Part.Face(w).Area - a) < 1e-6 and Part.Face(w).isInside(p, 1e-6, True)
                   for j in used for w in faces[j].Wires if not w.isSame(faces[j].OuterWire)):
            out.append(p)
    return out


def regions(sketch):
    """Closed regions of a sketch: name, area, an inner point (x, y) for at=, hole count and
    the features that use it (a whole-sketch feature uses every region)."""
    s = _sk(sketch)
    faces = _faces_of(s)
    if not faces:
        raise FdmkitError(f'{s.Name}: no closed regions')
    users = _region_users(s.Document).get(s.Name, [])
    out = []
    for i, f in enumerate(faces):
        holes = f' holes {len(f.Wires) - 1}' if len(f.Wires) > 1 else ''
        by = [o.Name for o, idx in users if idx is None or i in idx]
        out.append(f'InternalFace{i + 1} A {f.Area:.1f} at {_at(_inner_point(f))}{holes}'
                   + (f' <- {",".join(by)}' if by else ''))
    return f'{s.Name}: {len(faces)} regions: ' + ' | '.join(out)


def remap(feature, *at):
    """Point a profile feature (Pad, Pocket, Revolution, Groove) at the regions under points
    at (sketch coords) after a sketch edit lost them; no points = the whole sketch."""
    f = _obj(feature)
    if 'Profile' not in f.PropertiesList or not f.Profile:
        raise FdmkitError(f'{f.Name}: no sketch profile')
    s = _sk(f.Profile[0])
    f.Profile = (s, _region_names(s, list(at))) if at else s
    return _finish(f, s)


# ---------------------------------------------------------------- features
def _bb(sh):
    """Exact bounding box. Shape.BoundBox boxes the display mesh once the GUI has tessellated
    the shape, so a Ø40 cylinder reads 39.9 with coarse view settings."""
    try:
        return sh.optimalBoundingBox(False, False)      # no triangulation, no shape tolerance
    except RuntimeError:                                # null or empty shape: 'Bnd_Box is void'
        return sh.BoundBox


# (doc name, object name) -> [shape, valid, volume] of the shape last examined. isValid() costs
# more than the boolean that made the shape and FreeCAD caches neither; a recompute that
# rebuilds the shape gives a new TShape, so a stale entry never matches.
_facts = {}


def _fact(o, sh, i, compute):
    key = (o.Document.Name, o.Name)
    e = _facts.get(key)
    if e is None or not e[0].isPartner(sh):
        if len(_facts) > 400:
            _facts.clear()
        e = _facts[key] = [sh, None, None]
    if e[i] is None:
        e[i] = compute(sh)
    return e[i]


def _valid(o, sh=None):
    """sh.isValid() for the non-null shape sh of object o, remembered per shape."""
    return _fact(o, o.Shape if sh is None else sh, 1, lambda x: x.isValid())


def _vol(o, sh=None):
    """Volume of the non-null shape sh of object o, remembered per shape."""
    return _fact(o, o.Shape if sh is None else sh, 2, lambda x: x.Volume)


# (doc name, a, b) -> [shape a, shape b, placement of b seen from a, common volume]. The boolean
# is all check() costs (MotorHousing: 5 s for 17 pairs, a 75 link assembly: 68 s for 269) and most
# pairs are unchanged between two calls: same two TShapes, same relative placement.
_pairs = {}


def _cache_keep():
    return dict(_facts), dict(_pairs)


def _cache_back(keep):
    """After a rollback: the entries from before the call again, in place of those of the
    reverted shapes (one entry per object or pair), so the next check() finds the old shapes."""
    _facts.update(keep[0])
    _pairs.update(keep[1])


def _common_vol(a, sa, b, sb):
    """Volume of the intersection of the world shapes sa and sb of objects a and b."""
    key = (a.Document.Name, a.Name, b.Name)
    rel = sa.Placement.inverse().multiply(sb.Placement)
    e = _pairs.get(key)
    if e is None or not (e[0].isPartner(sa) and e[1].isPartner(sb) and e[2].isSame(rel, 1e-9)):
        if len(_pairs) > 4000:
            _pairs.clear()
        e = _pairs[key] = [sa, sb, rel, sa.common(sb).Volume]
    return e[3]


def _shape(sh, v=None):
    bb = _bb(sh)
    return f'V {sh.Volume if v is None else v:.1f} bb {bb.XLength:.1f}x{bb.YLength:.1f}x{bb.ZLength:.1f}'


def _inherit_look(f, src):
    """Give a new Tip feature the part's look: a Body is drawn with its Tip's appearance and
    Body.newObject() leaves the default grey. A coloured Body wins over src (the feature f
    replaces), else one grey feature made outside fdmkit greys every later one; a Body
    still at the default look passes on the look of src."""
    if not App.GuiUp:
        return
    try:
        b = f.ViewObject
        body = f.getParentGeoFeatureGroup()
        if (body is not None and body.TypeId == 'PartDesign::Body' and body.ViewObject
                and body.ViewObject.ShapeAppearance[0].DiffuseColor != b.ShapeAppearance[0].DiffuseColor):
            src = body
        if src is None:
            return
        a = src.ViewObject
        for prop in ('ShapeAppearance', 'Transparency', 'LineColor', 'PointColor'):
            if prop in a.PropertiesList and prop in b.PropertiesList:
                setattr(b, prop, getattr(a, prop))
    except Exception:       # a view property must never fail the call
        pass


def _setq(o, prop, v):
    if isinstance(v, str):
        o.setExpression(prop, _expr(v))
    else:
        setattr(o, prop, v)


def _pick(table, value, arg):
    """table[value], or an FdmkitError listing the accepted values."""
    try:
        return table[value]
    except (KeyError, TypeError):
        raise FdmkitError(f'{arg}={value!r}: expected {", ".join(map(str, table))}') from None


def _sketch_body(s):
    """The Body that owns sketch s (a feature must live there), else the active Body."""
    return _owner(s)


def _feature(kind, name, sketch, at=None):
    if name:
        _free(name)
    s = _sk(sketch)
    sub = _region_names(s, at) if at is not None else None
    f = _sketch_body(s).newObject(kind, name or kind.split('::')[1].lower())
    f.Profile = (s, sub) if sub else s
    return f, s


def _finish(f, s):
    """s = the profile sketch to hide, or None for a feature without one."""
    prev = f.BaseFeature
    _rc(f.Document)
    bad = [o for o in (s, f) if o and _bad(o)]
    if bad:
        loose = _sk_loose(s, False) if s else ''
        raise FdmkitError('; '.join(f'{o.Name}: {o.getStatusString()}' for o in bad)
                          + (f'; {s.Name}: {loose}' if loose else ''))
    sh = f.Shape
    if sh.isNull() or not _valid(f, sh) or len(sh.Solids) != 1:
        raise FdmkitError(f'{f.Name}: ' + ('no shape' if sh.isNull() else f'solids {len(sh.Solids)}'))
    v = _vol(f, sh)
    if prev and not prev.Shape.isNull() and abs(v - _vol(prev)) < 1e-6:
        hint = ('profile misses the solid or points away: try reverse=True'
                if 'Reversed' in f.PropertiesList and f.TypeId != 'PartDesign::Thickness'
                else 'nothing to cut or remove there')
        raise FdmkitError(f'{f.Name}: changed nothing (V {v:.1f}); {hint}')
    if s:
        s.Visibility = False
    _inherit_look(f, prev or f.getParentGeoFeatureGroup())
    if prev:
        prev.Visibility = False
    return f'{f.Name}: OK ' + _shape(sh, v)


_SIDES = {'one': 'One side', 'two': 'Two sides', 'sym': 'Symmetric'}
_STARTS = {'profile': 'Profile plane', 'offset': 'Offset', 'reference': 'Reference'}
_OPERATIONS = {'subtract': 'Subtraction', 'common': 'Common'}


def _need(o, *props):
    missing = [p for p in props if p not in o.PropertiesList]
    if missing:
        raise FdmkitError(f'{o.TypeId}: unavailable properties {", ".join(missing)}')


def _set_start(f, start, offset, reference):
    if start not in _STARTS:
        raise FdmkitError(f"start: expected {', '.join(_STARTS)}")
    if start == 'profile':
        if offset != 0 or reference is not None:
            raise FdmkitError('start=profile takes no offset or reference')
        return
    _need(f, 'StartType')
    if _STARTS[start] not in f.getEnumerationsOfProperty('StartType'):
        raise FdmkitError(f'{f.TypeId}: start={start} unavailable')
    if start == 'offset':
        if reference is not None:
            raise FdmkitError('start=offset takes no reference')
        _need(f, 'StartOffset')
        _setq(f, 'StartOffset', offset)
    else:
        if reference is None or offset != 0:
            raise FdmkitError('start=reference needs a plane, Feature.FaceN or sketch region and no offset')
        _need(f, 'StartReference')
        if isinstance(reference, tuple):   # (sketch, (x, y)): the region under the point
            s = _sk(reference[0])
            f.StartReference = (s, _region_names(s, reference[1]))
        else:
            m = _SUB.fullmatch(reference) if reference not in _ORIGIN else None
            if m and m[2].startswith('Face'):       # a face of the solid, as sel() prints it
                f.StartReference = (_obj(m[1]), [m[2]])
            else:
                ref = _origin(_owner(f), reference) if reference in _ORIGIN else _obj(reference)
                if ref.TypeId not in ('PartDesign::Plane', 'App::Plane'):
                    raise FdmkitError(f"{reference}: not a plane or 'Feature.FaceN'; "
                                      'a sketch region is (sketch, (x, y))')
                f.StartReference = (ref, [''])
    f.StartType = _STARTS[start]


def _set_operation(f, operation):
    if operation not in _OPERATIONS:
        raise FdmkitError('operation: expected subtract or common')
    _need(f, 'Operation')
    value = _OPERATIONS[operation]
    if value not in f.getEnumerationsOfProperty('Operation'):
        raise FdmkitError(f'{f.TypeId}: operation={operation} unavailable')
    f.Operation = value


def _set_side(f, side, length2):
    """SideType; side='two' needs its own second length (FreeCAD's hidden default is 5-10 mm)."""
    f.SideType = _pick(_SIDES, side, 'side')
    if (side == 'two') != (length2 is not None):
        raise FdmkitError("side='two' needs the second length (length2/depth2), other sides take none")
    if length2 == 'through':
        f.Type2 = 'ThroughAll'
    elif length2 is not None:
        f.Type2 = 'Length'
        _setq(f, 'Length2', length2)


_UPTO = {'first': 'UpToFirst', 'last': 'UpToLast'}


def _set_upto(f, up_to, side):
    """End the pad/pocket at a plane or 'Feature.FaceN' (it follows that face), or at the
    'first' / 'last' face it meets. Type goes first: setting it resets SideType."""
    if side != 'one':
        raise FdmkitError("up_to works with side='one' only")
    kind = _UPTO.get(up_to) if isinstance(up_to, str) else None
    if kind and kind not in f.getEnumerationsOfProperty('Type'):
        raise FdmkitError(f'{f.TypeId}: up_to={up_to!r} unavailable')
    f.Type = kind or 'UpToFace'
    if not kind:
        f.UpToFace = _ref(up_to, _owner(f))


def pad(sketch, length=None, name=None, side='one', reverse=False,
        start='profile', offset=0, reference=None, at=None, length2=None, up_to=None):
    """at: (x, y) or [(x, y), ...] in sketch coords picks only the regions under
    those points (26.3 sketch internals); None pads the whole sketch.
    side='two' pads length one way and length2 the other.
    up_to (instead of length): plane, datum or 'Feature.FaceN' to stop at, 'first' or 'last'."""
    if (length is None) == (up_to is None):
        raise FdmkitError('pad: give a length or up_to, not both')
    f, s = _feature('PartDesign::Pad', name, sketch, at)
    if up_to is not None:
        _set_upto(f, up_to, side)
    else:
        _setq(f, 'Length', length)
    _set_side(f, side, length2)
    f.Reversed = reverse
    _set_start(f, start, offset, reference)
    return _finish(f, s)


def pocket(sketch, depth='through', name=None, side='one', reverse=False,
           start='profile', offset=0, reference=None, operation='subtract', at=None, depth2=None,
           up_to=None):
    """up_to (instead of depth): plane, datum or 'Feature.FaceN' the cut stops at, or 'first'."""
    if up_to is not None and depth != 'through':
        raise FdmkitError('pocket: give a depth or up_to, not both')
    f, s = _feature('PartDesign::Pocket', name, sketch, at)
    if up_to is not None:
        _set_upto(f, up_to, side)
    elif depth == 'through':
        f.Type = 'ThroughAll'
    else:
        _setq(f, 'Length', depth)
    _set_side(f, side, depth2)
    f.Reversed = reverse
    _set_start(f, start, offset, reference)
    _set_operation(f, operation)
    return _finish(f, s)


_DRILL = {'flat': 'Flat', 'angled': 'Angled'}


def hole(sketch, diameter, depth='through', name=None, start='profile',
         offset=0, reference=None, thread_type=None, thread_size=None,
         model_thread=False, cosmetic_thread=True, operation='subtract', drill_point='flat',
         reverse=False):
    """PartDesign Hole on fully constrained circle centres; cosmetic thread is metadata.
    Instead of a sketch: circular edges of the Tip ('Feature.EdgeN', (x, y, z) or a list) re-drill
    existing holes on their own axes (clearance in one half, thread in the other); the direction
    is found by itself. reverse=True drills a sketch hole against the sketch normal.
    Threaded: diameter is the nominal size (4 -> M4x0.7) unless thread_size is given;
    FreeCAD then sets the tap drill diameter. drill_point='angled' adds the 118° cone
    BELOW depth (it can pierce a thin floor); 'flat' keeps the floor at depth."""
    if thread_type is None and (thread_size is not None or model_thread):
        raise FdmkitError('hole: thread_type required for thread_size or model_thread')
    point = _pick(_DRILL, drill_point, 'drill_point')
    on_edges = isinstance(sketch, (list, tuple)) or (isinstance(sketch, str) and _SUB.fullmatch(sketch))
    if on_edges:
        if name:
            _free(name)
        tip, subs = _edges(sketch, 'hole', None)
        if not subs or any(not isinstance(tip.Shape.getElement(e).Curve, Part.Circle) for e in subs):
            raise FdmkitError('hole: the edges must be circular edges of the Tip')
        f, s = _owner(tip).newObject('PartDesign::Hole', name or 'hole'), None
        f.Profile = (tip, subs)
        _rc(f.Document)         # a Hole needs its base recomputed before its properties are set
    else:
        f, s = _feature('PartDesign::Hole', name, sketch)
    f.Reversed = reverse
    if depth == 'through':
        f.DepthType = 'ThroughAll'
    else:
        f.DepthType = 'Dimension'
        _setq(f, 'Depth', depth)
        f.DrillPoint = point
    _set_start(f, start, offset, reference)
    _set_operation(f, operation)
    thread = ''
    if thread_type is not None:
        if thread_type not in f.getEnumerationsOfProperty('ThreadType'):
            raise FdmkitError(f'hole: thread type {thread_type} unavailable')
        f.Threaded = True
        f.ThreadType = thread_type
        sizes = f.getEnumerationsOfProperty('ThreadSize')
        if thread_size is None:     # nominal from the diameter: 4 -> 'M4x0.7'
            nom = _num(_val(f, diameter))
            thread_size = next((z for z in sizes if re.fullmatch(rf'M{re.escape(nom)}x[\d.]+', z)), None)
            if thread_size is None:
                raise FdmkitError(f'hole: no {thread_type} size for nominal {nom}; '
                                  f'thread_size= one of {", ".join(sizes[:12])} ...')
        elif thread_size not in sizes:
            raise FdmkitError(f'hole: thread size {thread_size!r} unavailable; '
                              f'e.g. {", ".join(z for z in sizes if z.startswith("M3") or z.startswith("M4"))}')
        f.ThreadSize = thread_size
        f.ModelThread = bool(model_thread)
        f.CosmeticThread = bool(cosmetic_thread)
    else:
        _setq(f, 'Diameter', diameter)
    if on_edges and not reverse:        # an edge has no side: drill into the material
        _rc(f.Document)
        if abs(f.Shape.Volume - f.BaseFeature.Shape.Volume) < 1e-6:
            f.Reversed = True
    r = _finish(f, s)
    if thread_type is not None:
        thread = f', {f.ThreadSize} drill {_num(f.Diameter)}'
    return r + thread


_TYPES = {'angle': 'Angle', 'up_to_face': 'UpToFace', 'up_to_first': 'UpToFirst',
          'up_to_last': 'UpToLast', 'through': 'ThroughAll'}


def _set_type(f, type, up_to):
    if type not in _TYPES or _TYPES[type] not in f.getEnumerationsOfProperty('Type'):
        raise FdmkitError(f'{f.TypeId}: type={type} unavailable')
    if (type == 'up_to_face') != (up_to is not None):
        raise FdmkitError('type=up_to_face needs up_to (a plane or Feature.FaceN); other types take none')
    f.Type = _TYPES[type]
    if up_to is not None:
        f.UpToFace = _ref(up_to, _owner(f))


def _rotation(sketch, kind, angle, axis, name, side, reverse,
              start, offset, reference, project_axis, type, up_to, operation=None, at=None):
    if axis not in ('V_Axis', 'H_Axis', 'X', 'Y', 'Z'):
        raise FdmkitError('axis: expected V_Axis, H_Axis, X, Y or Z')
    f, s = _feature(kind, name, sketch, at)
    f.ReferenceAxis = (s, [axis]) if axis in ('V_Axis', 'H_Axis') else (_origin(_owner(f), axis), [''])
    _setq(f, 'Angle', angle)
    f.SideType = _pick(_SIDES, side, 'side')
    f.Reversed = reverse
    _set_start(f, start, offset, reference)
    _set_type(f, type, up_to)
    if project_axis:
        _need(f, 'ProjectAxis')
        f.ProjectAxis = True
    if operation is not None:
        _set_operation(f, operation)
    return _finish(f, s)


def revolve(sketch, angle=360, axis='V_Axis', name=None, side='one',
            reverse=False, start='profile', offset=0, reference=None,
            project_axis=False, type='angle', up_to=None, at=None):
    """axis: sketch 'V_Axis'/'H_Axis' or body origin 'X'/'Y'/'Z'.
    type: 'angle', 'up_to_face' (up_to = plane or Feature.FaceN), 'up_to_first', 'up_to_last'.
    at: (x, y) or a list picks only the sketch regions under those points, as in pad()."""
    return _rotation(sketch, 'PartDesign::Revolution', angle, axis, name, side,
                     reverse, start, offset, reference, project_axis, type, up_to, at=at)


def groove(sketch, angle=360, axis='V_Axis', name=None, side='one',
           reverse=False, start='profile', offset=0, reference=None,
           project_axis=False, operation='subtract', type='angle', up_to=None, at=None):
    """Subtractive rotational feature, optionally using 26.3 Common mode.
    type: 'angle', 'up_to_face' (up_to = plane or Feature.FaceN), 'up_to_first', 'through'.
    at: (x, y) or a list picks only the sketch regions under those points, as in pad()."""
    return _rotation(sketch, 'PartDesign::Groove', angle, axis, name, side,
                     reverse, start, offset, reference, project_axis, type, up_to, operation, at)


def _solid_tail(b):
    """Last solid feature of the body (a Tip candidate)."""
    return [o for o in b.Group if o.isDerivedFrom('PartDesign::Feature')][-1]


def _pattern(kind, who, features, name, suppressed):
    """New PartDesign pattern of features in their own Body, suppressed instances set."""
    fs = [_obj(x) for x in ([features] if isinstance(features, str) else features)]
    b = _owner(fs[0]) if fs else _body()
    if not fs or any(f not in b.Group or not f.isDerivedFrom('PartDesign::Feature') for f in fs):
        raise FdmkitError(f'{who}: originals must be features of one Body')
    if any(not isinstance(i, int) or i < 0 for i in suppressed):
        raise FdmkitError(f'{who}: suppressed indices must be integers >= 0')
    if name:
        _free(name)
    f = b.newObject(kind, name or who)
    b.Tip = f       # newObject leaves Tip on the original: later features would skip the pattern
    f.Originals = fs
    _suppressed.pop(f.Name, None)       # a rolled-back call may have left one for this name
    if suppressed:
        _need(f, 'SuppressedIndices')
        _suppressed[f.Name] = sorted(set(suppressed))
    return f, fs


_suppressed = {}    # pattern name -> indices, set once the counts are known


def _pattern_done(f, fs):
    idx = _suppressed.pop(f.Name, None)
    if idx:     # set last: FreeCAD drops indices beyond the current count
        f.SuppressedIndices = idx
        if list(f.SuppressedIndices) != idx:
            raise FdmkitError(f'{f.Name}: suppressed {idx} outside the instances')
    _rc(f.Document)
    prev = f.BaseFeature                # a pattern gets its BaseFeature on recompute
    sh = f.Shape
    if _bad(f) or sh.isNull() or not _valid(f, sh) or len(sh.Solids) != 1:
        raise FdmkitError(f'{f.Name}: {f.getStatusString()} solids {len(sh.Solids)}')
    v = _vol(f, sh)
    if prev and not prev.Shape.isNull() and abs(v - _vol(prev)) < 1e-6:
        raise FdmkitError(f'{f.Name}: changed nothing (V {v:.1f}); instances miss the solid')
    _inherit_look(f, prev)
    for o in fs:
        o.Visibility = False
    return f'{f.Name}: OK ' + _shape(sh, v)


def polar(features, occurrences, axis='Z', angle=360, suppressed=(), name=None, reverse=False):
    """PartDesign PolarPattern; suppressed uses zero-based instance indices; reverse turns the
    other way (a second pattern mirrored to an existing one)."""
    if axis not in ('X', 'Y', 'Z'):
        raise FdmkitError('polar: axis must be X, Y or Z')
    if not isinstance(occurrences, int) or occurrences < 2:
        raise FdmkitError('polar: occurrences must be an integer >= 2')
    if any(isinstance(i, int) and i >= occurrences for i in suppressed):
        raise FdmkitError('polar: suppressed indices must be 0..occurrences-1')
    f, fs = _pattern('PartDesign::PolarPattern', 'polar', features, name, suppressed)
    f.Axis = (_origin(_owner(f), axis), [''])
    f.Occurrences = occurrences
    f.Reversed = reverse
    _setq(f, 'Angle', angle)
    return _pattern_done(f, fs)


def linear(features, direction, count, step=None, extent=None, direction2=None, count2=1,
           step2=None, extent2=None, reverse=False, reverse2=False, suppressed=(), name=None):
    """PartDesign LinearPattern along an origin axis or 'Feature.EdgeN': count instances step
    apart (or spread over extent); direction2/count2 make a grid in one feature (step2/extent2
    default to step/extent). suppressed:
    zero-based indices, on a grid (i, j) pairs = instance i along direction, j along direction2."""
    if not isinstance(count, int) or count < 1 or not isinstance(count2, int) or count2 < 1 \
            or count * count2 < 2:
        raise FdmkitError('linear: count and count2 must be integers >= 1, together >= 2')
    if (count2 > 1) != (direction2 is not None):
        raise FdmkitError('linear: direction2 and count2 > 1 go together')
    idx = []
    for i in suppressed:
        k = i[0] * count2 + i[1] if isinstance(i, tuple) and len(i) == 2 else i
        if not isinstance(k, int) or not 0 <= k < count * count2:
            raise FdmkitError(f'linear: suppressed {i} outside the {count}x{count2} instances')
        idx.append(k)
    f, fs = _pattern('PartDesign::LinearPattern', 'linear', features, name, ())
    for sfx, dirn, n, st, ex, rev in (('', direction, count, step, extent, reverse),
                                      ('2', direction2, count2,
                                       step if step2 is None and extent2 is None else step2,
                                       extent if step2 is None and extent2 is None else extent2, reverse2)):
        if dirn is None:
            continue
        if (st is None) == (ex is None) and n > 1:
            raise FdmkitError(f'linear: give step{sfx} or extent{sfx}')
        setattr(f, 'Direction' + sfx, _ref(dirn, _owner(f)))
        setattr(f, 'Occurrences' + sfx, n)
        setattr(f, 'Reversed' + sfx, rev)
        if st is not None:
            setattr(f, 'Mode' + sfx, 'Spacing')      # Spacing takes the step from Offset
            _setq(f, 'Offset' + sfx, st)
        elif ex is not None:
            setattr(f, 'Mode' + sfx, 'Extent')
            _setq(f, 'Length' + sfx, ex)
    if idx:
        _need(f, 'SuppressedIndices')
        _suppressed[f.Name] = sorted(set(idx))
    return _pattern_done(f, fs)


def circular(features, rings, radial, tangential, axis='Z', symmetry=1,
             start_at_shape=True, suppressed=(), name=None):
    """PartDesign CircularPattern (26.3): `rings` concentric circles `radial` apart about an
    origin axis, instances `tangential` apart along each circle, the count per circle a multiple
    of `symmetry`; start_at_shape = the first circle passes through the original."""
    if axis not in ('X', 'Y', 'Z'):
        raise FdmkitError('circular: axis must be X, Y or Z')
    if not all(isinstance(n, int) and n >= 1 for n in (rings, symmetry)):
        raise FdmkitError('circular: rings and symmetry must be integers >= 1')
    f, fs = _pattern('PartDesign::CircularPattern', 'circular', features, name, suppressed)
    f.Axis = (_origin(_owner(f), axis), [''])
    f.NumberCircles = rings
    f.Symmetry = symmetry
    f.StartAtShape = start_at_shape
    _setq(f, 'RadialDistance', radial)
    _setq(f, 'TangentialDistance', tangential)
    return _pattern_done(f, fs)


def path_pattern(features, path, count=None, spacing=None, align=False, suppressed=(), name=None):
    """PartDesign PathPattern (26.3) along an edge ('sketch.Edge1', 'Feature.Edge4') or a whole
    sketch: count instances spread over the path, spacing apart, or both. The first instance is the
    original (RelativeToFirst); align turns instances with the path tangent."""
    if count is None and spacing is None:
        raise FdmkitError('path_pattern: give count, spacing or both')
    f, fs = _pattern('PartDesign::PathPattern', 'path_pattern', features, name, suppressed)
    f.Path = _ref(path)
    f.RelativeToFirst = True    # False places the original as if it sat at the path start
    f.Align = align
    f.SpacingMode = ('Fixed count' if spacing is None else 'Fixed spacing' if count is None
                     else 'Fixed count and spacing')
    if count is not None:
        f.Count = count
    if spacing is not None:
        _setq(f, 'Spacing', spacing)
    return _pattern_done(f, fs)


def point_pattern(features, points, suppressed=(), name=None):
    """PartDesign PointPattern (26.3) at the points of a sketch (or 'Feature.VertexN');
    the first point is the original's position."""
    f, fs = _pattern('PartDesign::PointPattern', 'point_pattern', features, name, suppressed)
    f.PointObject = _ref(points)
    return _pattern_done(f, fs)


def _faces(faces, who):
    """(Tip feature, [FaceN, ...]) from 'Feature.Face3' names of the Body Tip ('Body.Face3' too).
    A dress-up on an earlier feature rebases onto it and drops every later feature."""
    refs = [_ref(x) for x in ([faces] if isinstance(faces, str) else faces)]
    if not refs or len({o.Name for o, _ in refs}) != 1 or any(not s[0].startswith('Face') for _, s in refs):
        raise FdmkitError(f"{who}: faces must be 'Feature.FaceN' of one feature")
    base = refs[0][0]
    b = base if base.TypeId == 'PartDesign::Body' else _owner(base)
    if base == b:
        base = b.Tip
    if base != b.Tip:
        raise FdmkitError(f'{who}: faces must be on the Tip {b.Tip.Name if b.Tip else "(none)"}, not {base.Name} '
                          '(an earlier feature would drop the later ones); name them on the Tip')
    return base, [s[0] for _, s in refs]


def defeature(faces, name=None):
    """PartDesign Defeaturing (26.3): removes the faces ('Feature.Face7' or a list) and heals the
    solid, e.g. holes, fillets or bosses of an imported base feature."""
    if name:
        _free(name)
    base, subs = _faces(faces, 'defeature')
    f = _owner(base).newObject('PartDesign::Defeaturing', name or 'defeature')
    f.Base = (base, subs)
    return _finish(f, None)


_THICK = {'skin': 'Skin', 'recto_verso': 'RectoVerso'}
_JOINS = {'arc': 'Arc', 'intersection': 'Intersection'}


def thickness(faces, value, mode='skin', join='arc', inward=True, name=None):
    """PartDesign Thickness: hollow the solid, removing the faces. mode 'skin' = a wall of value
    inside the faces (inward=False: outside), 'recto_verso' (26.3) = half the value on each
    side; join 'arc' or 'intersection'."""
    if name:
        _free(name)
    base, subs = _faces(faces, 'thickness')
    f = _owner(base).newObject('PartDesign::Thickness', name or 'thickness')
    f.Base = (base, subs)
    _setq(f, 'Value', value)
    f.Mode = _pick(_THICK, mode, 'mode')
    f.Join = _pick(_JOINS, join, 'join')
    f.Reversed = inward                 # FreeCAD's Reversed (default True) means inwards
    return _finish(f, None)


_EDGE_SEL = re.compile(r'([|<>])([XYZ])')


def _edge_pick(sh, x, who):
    """EdgeN names of shape sh for one selector: '|Z', '>Z', '<Z' or a point (x, y, z)."""
    if isinstance(x, tuple):
        if len(x) != 3:
            raise FdmkitError(f'{who}: a point is (x, y, z)')
        v = Part.Vertex(V(*map(float, x)))
        return [f'Edge{min((e.distToShape(v)[0], i) for i, e in enumerate(sh.Edges, 1))[1]}']
    m = _EDGE_SEL.fullmatch(x) if isinstance(x, str) else None
    if not m:
        raise FdmkitError(f"{who}: edges are 'all', '|Z', '>Z', '<Z', (x, y, z) or 'Feature.EdgeN', not {x!r}")
    op, i = m[1], 'XYZ'.index(m[2])
    if op == '|':
        ax = V(*[float(k == i) for k in range(3)])
        hit = [n for n, e in enumerate(sh.Edges, 1) if isinstance(e.Curve, Part.Line)
               and e.Curve.Direction.cross(ax).Length < 1e-7]
    else:
        bb = _bb(sh)
        lim = (bb.XMax, bb.YMax, bb.ZMax)[i] if op == '>' else (bb.XMin, bb.YMin, bb.ZMin)[i]
        hit = []
        for n, e in enumerate(sh.Edges, 1):
            pts = [v.Point for v in e.Vertexes] + [e.valueAt((e.FirstParameter + e.LastParameter) / 2)]
            if all(abs(p[i] - lim) < 1e-6 for p in pts):
                hit.append(n)
    if not hit:
        raise FdmkitError(f'{who}: no edge matches {x!r}')
    return [f'Edge{n}' for n in hit]


def _edges(edges, who, body):
    """(Tip feature, [EdgeN, ...] or None for every edge). A dress-up on an earlier feature
    would rebase onto it and drop the later ones, so the edges are always the Tip's."""
    items = edges if isinstance(edges, list) else [edges]
    named = [_ref(x) for x in items if isinstance(x, str) and _SUB.fullmatch(x)]
    if any(not s[0].startswith('Edge') for _, s in named) or len({o.Name for o, _ in named}) > 1:
        raise FdmkitError(f"{who}: named edges must be 'Feature.EdgeN' of one feature")
    base = named[0][0] if named else None
    if body is not None:
        b = _obj(body)
    elif base is not None:
        b = base if base.TypeId == 'PartDesign::Body' else _owner(base)
    else:
        b = _body()
    if b.TypeId != 'PartDesign::Body' or b.Tip is None or b.Tip.Shape.isNull():
        raise FdmkitError(f'{who}: {b.Name} is not a Body with a solid')
    tip = b.Tip
    if base is not None and base not in (b, tip):
        raise FdmkitError(f'{who}: edges must be on the Tip {tip.Name}, not {base.Name} '
                          '(an earlier feature would drop the later ones); name them on the Tip')
    if not items:
        raise FdmkitError(f'{who}: no edges')
    if 'all' in items:
        return tip, None
    subs = [s[0] for _, s in named]
    for x in items:
        if not (isinstance(x, str) and _SUB.fullmatch(x)):
            subs += _edge_pick(tip.Shape, x, who)
    return tip, list(dict.fromkeys(subs))


def _dressup(kind, who, edges, body, name, setup):
    if name:
        _free(name)
    tip, subs = _edges(edges, who, body)
    f = _owner(tip).newObject(kind, name or who)
    f.Base = (tip, subs or [])
    f.UseAllEdges = subs is None
    setup(f)
    try:
        return _finish(f, None) + ('' if subs is None else f' edges {len(subs)}')
    except FdmkitError as e:
        if 'BRep_API' not in str(e):
            raise
        raise FdmkitError(f'{e}: the {who} reaches the next edge or eats a whole face; keep it below that '
                          'size (19.99 for 20), take fewer edges or put the shape into the sketch') from None


_CHAMFERS = ('Equal distance', 'Two distances', 'Distance and Angle')


def chamfer(edges, size, size2=None, angle=None, body=None, name=None):
    """PartDesign Chamfer on edges of the Body Tip: 'all', '|Z' (straight edges along the axis),
    '>Z' / '<Z' (edges in the top / bottom plane of the bounding box), (x, y, z) = nearest edge,
    'Feature.EdgeN' as sel() prints, or a list. size2 = second leg, angle = deg from the first face."""
    if size2 is not None and angle is not None:
        raise FdmkitError('chamfer: size2 or angle, not both')

    def setup(f):
        _setq(f, 'Size', size)
        f.ChamferType = _CHAMFERS[1 if size2 is not None else 2 if angle is not None else 0]
        if size2 is not None:
            _setq(f, 'Size2', size2)
        if angle is not None:
            _setq(f, 'Angle', angle)
    return _dressup('PartDesign::Chamfer', 'chamfer', edges, body, name, setup)


def fillet(edges, r, body=None, name=None):
    """PartDesign Fillet of radius r on edges of the Body Tip; edges as in chamfer(). FDM: only
    edges along print Z (rules.md \"Edges, by print direction\")."""
    return _dressup('PartDesign::Fillet', 'fillet', edges, body, name, lambda f: _setq(f, 'Radius', r))


def move(feature, after):
    """Move a feature or sketch to just after another one in its Body."""
    f, t = _obj(feature), _obj(after)
    b = _owner(f)
    before = {o.Name for o in b.Group if _bad(o)}
    tip = b.Tip
    tip_last = tip == _solid_tail(b)
    b.removeObject(f)       # moves the Tip back when f is the Tip
    b.insertObject(f, t, True)
    if tip_last:
        b.Tip = _solid_tail(b)
    elif tip == f:
        b.Tip = f
    _rc(f.Document)
    bad = [o for o in b.Group if _bad(o) and o.Name not in before]
    if bad:
        raise FdmkitError('move: ' + '; '.join(f'{o.Name}: {o.getStatusString()}' for o in bad))
    return f'{f.Name}: after {t.Name}'


def mirror(features, plane='XY', name=None):
    """PartDesign::Mirrored of features (a name or a list) about a body origin plane or datum,
    placed after the last of them. A Body name mirrors its whole shape (one half modelled,
    TransformMode 'Whole shape'), as the new Tip."""
    fs = [_obj(x) for x in ([features] if isinstance(features, str) else features)]
    whole = len(fs) == 1 and fs[0].TypeId == 'PartDesign::Body'
    b = fs[0] if whole else _owner(fs[0]) if fs else _body()
    if whole and (b.Tip is None or b.Tip.Shape.isNull()):
        raise FdmkitError(f'mirror: {b.Name} has no solid')
    if name:
        _free(name)
    ref = _origin(b, plane) if plane in _ORIGIN else _obj(plane)
    m = b.newObject('PartDesign::Mirrored', name or 'Mirrored')
    if whole:
        _need(m, 'TransformMode')
        m.TransformMode = 'Whole shape'
    else:
        m.Originals = fs
    m.MirrorPlane = (ref, [''])
    last = m if whole else max(fs, key=b.Group.index)
    if not whole and b.Group.index(m) != b.Group.index(last) + 1:
        b.removeObject(m)
        b.insertObject(m, last, True)
    if b.Tip is None or b.Group.index(m) > b.Group.index(b.Tip):
        b.Tip = m       # else the mirrored half is outside the Body shape (same trap as patterns)
    _rc(m.Document)
    sh = m.Shape
    if _bad(m) or sh.isNull() or not _valid(m, sh) or len(sh.Solids) != 1:
        raise FdmkitError(f'{m.Name}: {m.getStatusString()} solids {len(sh.Solids)}')
    prev = m.BaseFeature
    if whole and prev and abs(_vol(m, sh) - _vol(prev)) < 1e-6:
        raise FdmkitError(f'{m.Name}: changed nothing; the Body already lies on both sides of {plane}')
    _inherit_look(m, prev)
    if whole and prev:
        prev.Visibility = False
    return f'{m.Name}: OK ' + _shape(sh, _vol(m, sh))


# ---------------------------------------------------------------- inspect
def chk(body=None):
    """Whole Body (default the active one): sketches at DoF 0, features valid, one valid solid."""
    b = _obj(body) if body else _body()
    if b.TypeId != 'PartDesign::Body':
        raise FdmkitError(f'{b.Name}: not a Body')
    issues = []
    for o in b.Group:
        if o.TypeId == 'Sketcher::SketchObject':
            e = _sk_issue(o)
            if e:
                issues.append(f'{o.Name}: {e}')
        elif _bad(o):
            issues.append(f'{o.Name}: {o.getStatusString()}')
    t = b.Tip
    if t is None or t.Shape.isNull():
        return 'ERR ' + ('; '.join(issues) or 'empty body')
    sh = t.Shape
    if not _valid(t, sh):
        issues.append('tip shape invalid')
    if len(sh.Solids) != 1:
        issues.append(f'solids {len(sh.Solids)}')
    return 'ERR ' + '; '.join(issues) if issues else f'OK {t.Name} ' + _shape(sh, _vol(t, sh))


def why(name):
    o = _obj(name)
    if o.TypeId == 'Sketcher::SketchObject':
        loose = _sk_loose(o)
        return (f'{o.Name}: ' + (_sk_issue(o) or f'DoF 0, {o.ConstraintCount} constraints')
                + (f'; {loose}' if loose else ''))
    pr = getattr(o, 'Profile', None) if 'Profile' in o.PropertiesList else None
    sk_ = pr[0] if pr and getattr(pr[0], 'TypeId', '') == 'Sketcher::SketchObject' else None
    loose = '; '.join(x for x in (_sk_issue(sk_), _sk_loose(sk_, not (pr[1] and any(pr[1])))) if x) if sk_ and _bad(o) else ''
    return f'{o.Name}: {o.getStatusString()} {",".join(o.State)}' + (f' | profile {sk_.Name}: {loose}' if loose else '')


def tree():
    d = _doc()
    b = _body(d)
    s = _sheet(False, d)
    items = [f'{s.Name}({len(_aliases(s))})'] if s else []
    for o in b.Group:
        k = o.TypeId.split('::')[1].replace('SketchObject', 'Sketch')
        extra = f' DoF{o.DoF}' if k == 'Sketch' else ''
        items.append(f'{o.Name}:{k}{extra}' + ('*' if o == b.Tip else '') + ('!' if _bad(o) else ''))
    return ' | '.join(items)


def undo():
    """Undo the last committed call. Right after an ERR (rolled back, nothing to undo) it
    refuses once, naming what a second undo() would revert."""
    d = _doc()
    if not d.UndoCount:
        raise FdmkitError('undo: nothing to undo')
    last = d.UndoNames[0] if d.UndoNames else '?'
    if _rolled_back.pop(d.Name, False):
        raise FdmkitError(f"undo: the last call was rolled back, nothing to undo from it; "
                          f"undo() again reverts '{last}'")
    d.undo()
    _rc(d)
    return f"undo: reverted '{last}', {d.UndoCount} left"


# ---------------------------------------------------------------- model checks
def _bodies(d):
    """Part Bodies with a solid: not the shape Bodies of CAM tool bits."""
    bits = _bits(d)
    return [o for o in d.Objects if o.TypeId == 'PartDesign::Body' and o.Tip and o.Name not in bits]


def _fasteners(d):
    """Fasteners workbench objects (screws, nuts, washers)."""
    return [o for o in d.Objects if o.TypeId == 'Part::FeaturePython'
            and type(getattr(o, 'Proxy', None)).__module__.startswith('Fasteners')]


def _line_dist(p, c, n):
    """Distance from point p to the line through c along unit vector n."""
    w = p - c
    return (w - n * w.dot(n)).Length


def _frame(o):
    """Placement of o's containers in the document frame: sub-assemblies and Parts above it,
    followed through plain folders (a Link in a folder has no GeoFeatureGroup parent)."""
    pl = App.Placement()
    node = o
    while True:
        parent = next((p for p in node.InList if node in getattr(p, 'Group', ())), None)
        if parent is None:
            return pl
        if hasattr(parent, 'Placement'):
            pl = parent.Placement.multiply(pl)
        node = parent


def _world_shape(o):
    """o.Shape in the document frame, so parts of nested sub-assemblies compare correctly."""
    s = Part.Shape(o.Shape)     # the Shape of a real feature (Body, Fasteners screw) is immutable
    f = _frame(o)
    if not f.isIdentity():
        s.Placement = f.multiply(s.Placement)
    return s


def _off_axis(d, bodies, fasteners):
    """Fasteners whose axis runs through no cylindrical face of the given Bodies or of the
    document's App::Link instances (assembly parts live in other documents)."""
    if not fasteners:
        return []
    shapes = [_world_shape(b) for b in bodies if not b.Shape.isNull()]
    for o in d.Objects:
        if o.TypeId == 'App::Link' and o not in bodies:
            s = getattr(o, 'Shape', None)
            if s is None or s.isNull():
                continue
            shapes.append(_world_shape(o))
    cyl = [(f.Surface.Axis, f.Surface.Center) for s in shapes for f in s.Faces
           if f.Surface.TypeId == 'Part::GeomCylinder']
    out = []
    for o in fasteners:
        pl = _frame(o).multiply(o.Placement)
        ax = pl.Rotation.multVec(V(0, 0, 1))
        dist = [_line_dist(pl.Base, c, a) for a, c in cyl if abs(abs(a.dot(ax)) - 1) < 1e-4]
        if not dist or min(dist) > 1e-3:
            out.append(o.Name)
    return out


def _check_objs(names, d):
    """(objects, document) for check(*names): the active document, else the one other open
    document that has them all (assembly link names while a source document is active)."""
    def find(x, doc):
        return x if not isinstance(x, str) else doc.getObject(x) or next(iter(doc.getObjectsByLabel(x)), None)
    hit = [(doc, [find(x, doc) for x in names]) for doc in [d] + [x for x in App.listDocuments().values() if x != d]]
    hit = [(doc, objs) for doc, objs in hit if all(o is not None for o in objs)]
    if not hit:
        miss = [x for x in names if find(x, d) is None]
        raise FdmkitError(f'{", ".join(map(str, miss))}: not found in {d.Name}')
    if hit[0][0] != d and len(hit) > 1:
        raise FdmkitError(f'check: {", ".join(map(str, names))} exist in {", ".join(x.Name for x, _ in hit)}; '
                          'activate one')
    doc, objs = hit[0]
    owners = {o.Document.Name for o in objs}
    if len(owners) > 1:
        raise FdmkitError(f'check: objects of several documents ({", ".join(sorted(owners))})')
    return objs, objs[0].Document


def check(*bodies):
    """Whole document: each Body one valid solid, no object in error, sketches at DoF 0,
    no volume intersection between Bodies, every Fasteners object on a hole axis."""
    d = _doc()
    if bodies:
        bs, d = _check_objs(bodies, d)
    else:
        bs = _bodies(d)
    issues = []
    ok = []
    for b in bs:
        s = b.Shape
        if s.isNull():
            issues.append(f'{b.Name}: no shape')
            continue
        src = b.getLinkedObject(True)   # unscaled links to one source share its shape: validated once
        scale = getattr(b, 'ScaleVector', None)
        valid = _valid(src if src is not None and (scale is None or tuple(scale) == (1, 1, 1)) else b, s)
        n = len(s.Solids)
        if not valid or n != 1:
            issues.append(f'{b.Name}: {n} solids' + ('' if valid else ', invalid'))
        if valid:
            w = _world_shape(b)
            box = w.BoundBox            # may be the display mesh's box, inside the surface by its sag
            box.enlarge(0.05 + 0.005 * box.DiagonalLength)
            ok.append((b, w, box))
    for o in d.Objects:
        if o.TypeId.startswith('TechDraw'):
            continue
        if o.TypeId == 'Sketcher::SketchObject':
            e = _sk_issue(o)
            if e:
                issues.append(f'{o.Name}: {e}')
        elif _bad(o):
            issues.append(f'{o.Name}: {o.getStatusString()}')
    for i, (a, sa, ba) in enumerate(ok):
        for b, sb, bb in ok[i + 1:]:
            if ba.intersect(bb):
                v = _common_vol(a, sa, b, sb)
                if v > 1e-5:
                    issues.append(f'{a.Name} x {b.Name} {v:.4g} mm3')
    fs = _fasteners(d)
    issues += [f'{n}: off hole axis' for n in _off_axis(d, bs, fs)]
    if issues:
        return 'check: ERR ' + '; '.join(issues)
    return f'check: OK {len(bs)} bodies, {len(fs)} fasteners'


def _tangent_hole(h):
    """Name of the cylinder radius a Hole sketch circle sits tangent to, or None."""
    prof = h.Profile[0] if h.Profile else None
    base = h.BaseFeature.Shape if h.BaseFeature else None
    if prof is None or base is None or base.isNull():
        return None
    body = h.getParentGeoFeatureGroup()
    pl = prof.getGlobalPlacement()
    if body is not None:            # BaseFeature.Shape is in the Body's own frame
        pl = body.getGlobalPlacement().inverse().multiply(pl)
    n = pl.Rotation.multVec(V(0, 0, 1))
    for g in prof.Geometry:
        if getattr(g, 'TypeId', '') != 'Part::GeomCircle':
            continue
        c = pl.multVec(g.Center)
        for f in base.Faces:
            s = f.Surface
            if s.TypeId == 'Part::GeomCylinder' and abs(s.Axis.dot(n)) < 1e-6 \
                    and abs(_line_dist(c, s.Center, s.Axis) - s.Radius) < 1e-6:
                return s.Radius
    return None


_LINK_SUBS = ('App::PropertyLinkSub', 'App::PropertyLinkSubList',
              'App::PropertyLinkSubChild', 'App::PropertyLinkSubGlobal')


def _lost_refs(o):
    """[(property, ['?Face3', ...])] of element references that no longer resolve."""
    out = []
    for prop in o.PropertiesList:
        try:
            if o.getTypeIdOfProperty(prop) not in _LINK_SUBS:
                continue
            v = getattr(o, prop)
        except Exception:
            continue
        pairs = [v] if isinstance(v, tuple) and len(v) == 2 and not isinstance(v[0], tuple) else (v or [])
        subs = []
        for pair in pairs:
            if pair and len(pair) == 2:
                subs += [pair[1]] if isinstance(pair[1], str) else list(pair[1] or [])
        lost = [x for x in subs if x.startswith('?') or '.?' in x]
        if lost:
            out.append((prop, lost))
    return out


def lint():
    """Traps found in real models: profile sketches with open ends, ends that meet without
    a coincident constraint or edges lying on each other, a Hole sketch tangent to a cylinder
    (OCC drops holes at random), a countersink apex on the hole floor, deactivated sketches placed by
    plain numbers, expressions reaching into another Body, unused params aliases, lost
    sketch regions, sketch regions no feature uses beside features with picked regions."""
    d = _doc()
    out = []
    for h in d.Objects:
        if h.TypeId != 'PartDesign::Hole':
            continue
        r = _tangent_hole(h)
        if r is not None:
            out.append(f'{h.Name}: sketch tangent to R{r:g}, put it 1 mm outside')
        if h.HoleCutType == 'Countersink' and h.DepthType == 'Dimension':
            apex = h.HoleCutDiameter.Value / 2 / math.tan(math.radians(h.HoleCutCountersinkAngle.Value) / 2)
            if abs(apex - h.Depth.Value) < 1e-6:
                out.append(f'{h.Name}: countersink apex on the hole floor')
    for o in d.Objects:
        for prop, lost in _lost_refs(o):
            # 26.3 keeps the old shape of a feature whose sketch region or face vanished
            fix = f'remap("{o.Name}", (x, y))' if prop == 'Profile' else 'set it again'
            out.append(f'{o.Name}.{prop}: lost {",".join(lost)}, {fix}')
    for name, users in _region_users(d).items():
        # a profile that is closed by its numbers only opens with the next driver change
        loose = _sk_loose(d.getObject(name), any(idx is None for _, idx in users))
        if loose:
            out.append(f'{name}: {loose}')
        pts = _forgotten_regions(d.getObject(name), users)
        if pts:
            who = ','.join(o.Name for o, _ in users)
            out.append(f'{name}: region {", ".join(map(_at, pts))} in no feature, {who} use picked regions '
                       f'only: add it with at=, or remap(feature) = whole sketch')
    for o in d.Objects:
        if o.TypeId == 'Sketcher::SketchObject' and getattr(o, 'MapMode', '') == 'Deactivated' \
                and 'Placement' not in dict(o.ExpressionEngine) and o.Placement.Base.Length > 1e-9:
            out.append(f'{o.Name}: placed by numbers')
    body_of = {o.Name: o.getParentGeoFeatureGroup() for o in d.Objects
               if o.getParentGeoFeatureGroup() is not None
               and o.getParentGeoFeatureGroup().TypeId == 'PartDesign::Body'}
    for o in d.Objects:
        own = body_of.get(o.Name)
        if own is None:
            continue
        for prop, e in o.ExpressionEngine:
            for ref in dict.fromkeys(re.findall(r'(?<![\w.])([A-Za-z_]\w*)\.', e)):
                other = body_of.get(ref)
                if other is not None and other != own:
                    out.append(f'{o.Name}.{prop.lstrip(".")} -> {ref} in {other.Name}')
    s = _sheet(False, d)
    if s:
        used = ' '.join(e for o in d.Objects if o.TypeId != 'Spreadsheet::Sheet' for _, e in o.ExpressionEngine)
        for x in App.listDocuments().values():     # open documents that depend on this one
            try:
                if x.Name == d.Name or d.Name not in [y.Name for y in x.getDependentDocuments()]:
                    continue
            except Exception:
                continue
            used += ' ' + ' '.join(e for o in x.Objects for _, e in o.ExpressionEngine)
            used += ' ' + ' '.join(sh.getContents(c) for sh in x.Objects if sh.TypeId == 'Spreadsheet::Sheet'
                                   for c in sh.getUsedCells() if sh.getContents(c).startswith('='))
        used += ' ' + ' '.join(sh.getContents(c) for sh in d.Objects if sh.TypeId == 'Spreadsheet::Sheet'
                               for c in sh.getUsedCells() if sh.getContents(c).startswith('='))
        words = set(re.findall(r'\w+', used))
        out += [f'{s.Name}.{a}: unused' for a in _aliases(s) if a not in words]
    return 'lint: ' + ('; '.join(out) if out else 'OK')


def case(name, value, *bodies):
    """Set one sheet value, check(), restore it: a parametric stress test in one call.
    name is 'alias' (params) or 'sheet.alias'. TechDraw pages pause updating meanwhile."""
    d = _doc()
    sheet, alias = name.split('.', 1) if '.' in name else (PARAMS, name)
    sh = _sheet(False, d) if sheet == PARAMS else _obj(sheet)
    cell = _aliases(sh).get(alias) if sh else None
    if cell is None:
        raise FdmkitError(f'case: {name} not found')
    old = sh.getContents(cell)
    if isinstance(value, (int, float)):     # a bare number keeps the old cell's unit ('14' on '10 mm')
        unit = getattr(sh.get(alias), 'Unit', None)
        if unit is not None and str(unit) != 'Unit: ()' and getattr(sh.get(alias), 'UserString', ''):
            value = f'{value} {sh.get(alias).UserString.split()[-1]}'
    # inside run() with nothing pending in this document the trial is reverted by aborting the
    # transaction: the old shapes come back as they were, without the second recompute
    revert = _batch['mode'] is not None and not d.HasPendingTransaction and bool(d.getBookedTransactionID())
    marks, keep = (_marks(d), _cache_keep()) if revert else (None, None)
    pages = [p for p in d.Objects if p.TypeId == 'TechDraw::DrawPage' and p.KeepUpdated]
    for p in pages:
        p.KeepUpdated = False
    try:
        sh.set(cell, _cell(value))
        sh.recompute()
        d.recompute()
        r = check(*bodies)
    finally:
        if revert:
            d.abortTransaction()
            if not _settle(d, marks, False):    # the pages did not update: no view was redrawn
                d.recompute()
            _cache_back(keep)
            _rebook()
        else:
            sh.set(cell, old)
            sh.recompute()
            d.recompute()
            for p in pages:
                p.KeepUpdated = True
    return f'case {name}={value}: ' + r.split(': ', 1)[1]


def _describe(sh):
    if sh.ShapeType == 'Vertex':
        p = sh.Point
        return f'vertex ({p.x:.4g}, {p.y:.4g}, {p.z:.4g})'
    if sh.ShapeType == 'Face':
        s = sh.Surface
        if s.TypeId == 'Part::GeomPlane':
            n = sh.normalAt(0, 0)
            if abs(abs(n.z) - 1) < 1e-9:
                return f'plane Z {sh.BoundBox.ZMin:.4g}'
            return f'plane n({n.x:.3g}, {n.y:.3g}, {n.z:.3g})'
        if hasattr(s, 'Radius'):
            return (f'{s.TypeId[10:].lower()} R{s.Radius:.4g} D{2 * s.Radius:.4g}'
                    f' Z {_bb(sh).ZMin:.4g}..{_bb(sh).ZMax:.4g}')
        return s.TypeId[10:].lower()
    if sh.ShapeType == 'Edge':
        c = sh.Curve
        if hasattr(c, 'Radius'):
            return f'circle R{c.Radius:.4g} at ({c.Center.x:.4g}, {c.Center.y:.4g}, {c.Center.z:.4g})'
        return f'edge L{sh.Length:.4g}'
    return sh.ShapeType


def _axis(sh):
    """(point, unit direction) of a cylinder or cone face, a circle or line edge, a plane
    normal; None for other shapes."""
    if sh.ShapeType == 'Face':
        s = sh.Surface
        if s.TypeId in ('Part::GeomCylinder', 'Part::GeomCone'):
            return s.Center, V(s.Axis).normalize()
        if s.TypeId == 'Part::GeomPlane':
            return sh.Vertexes[0].Point, sh.normalAt(0, 0)
    elif sh.ShapeType == 'Edge':
        c = sh.Curve
        if c.TypeId == 'Part::GeomCircle':
            return c.Center, V(c.Axis).normalize()
        if c.TypeId == 'Part::GeomLine':
            return sh.Vertexes[0].Point, (sh.Vertexes[-1].Point - sh.Vertexes[0].Point).normalize()
    return None


def _region_at(own, leaf):
    """' at=(x, y)' for a sketch region picked in the 3D view (sketch.InternalFaceN)."""
    m = re.fullmatch(r'InternalFace(\d+)', leaf)
    if not m or getattr(own, 'TypeId', '') != 'Sketcher::SketchObject':
        return ''
    faces = own.InternalShape.Faces
    i = int(m[1]) - 1
    return f' at={_at(_inner_point(faces[i]))}' if i < len(faces) else ''


def sel():
    """What is selected in the GUI and, for two items, the distance between them, the angle
    between their axes/normals and, for parallel holes or circles, the distance of the axes.
    A sketch region shows its at=(x, y) point for pad/pocket/revolve/groove(at=)."""
    import FreeCADGui as Gui
    items, shapes = [], []
    for s in Gui.Selection.getSelectionEx('', 0):
        for sub in s.SubElementNames:
            sh = s.Object.getSubObject(sub)
            if sh is None or sh.isNull():
                continue
            shapes.append(sh)
            leaf = sub.split('.')[-1] or sub
            own = s.Object.getSubObject(sub, retType=1) if '.' in sub else s.Object
            # the leaf object (pad, sketch), not the container: 'Body.Face6' would name the Tip's Face6
            items.append(f'{(own or s.Object).Name}.{leaf} {_describe(sh)}' + _region_at(own, leaf))
    if not items:
        return 'sel: nothing selected'
    if len(shapes) == 2:
        a, b = shapes
        dist = a.distToShape(b)[0]
        if all(x.ShapeType == 'Face' and x.Surface.TypeId == 'Part::GeomPlane' for x in shapes):
            na = a.normalAt(0, 0)
            if abs(abs(na.dot(b.normalAt(0, 0))) - 1) < 1e-9:
                dist = abs((b.Vertexes[0].Point - a.Vertexes[0].Point).dot(na))
        items.append(f'distance {dist:.4g}')
        xa, xb = _axis(a), _axis(b)
        if xa and xb:
            ang = math.degrees(math.acos(min(1.0, abs(xa[1].dot(xb[1])))))
            items.append(f'angle {ang:.4g}°')
            round_ = [x for x in shapes if x.ShapeType == 'Edge' or x.Surface.TypeId != 'Part::GeomPlane']
            if ang < 1e-6 and len(round_) == 2:
                items.append(f'axes {(xb[0] - xa[0]).cross(xa[1]).Length:.4g} apart')
    return ' | '.join(items)


# ---------------------------------------------------------------- info
def _n(x):
    """A number as short text: 3 decimals, no trailing zeros, no '-0'."""
    return (f'{round(float(getattr(x, "Value", x)), 3) + 0.0:.3f}'.rstrip('0').rstrip('.')) or '0'


def _pt(v):
    return '(' + ', '.join(_n(c) for c in v) + ')'


def _box(sh):
    """'x a..b y a..b z a..b' of the exact bounding box."""
    b = _bb(sh)
    return f'x {_n(b.XMin)}..{_n(b.XMax)} y {_n(b.YMin)}..{_n(b.YMax)} z {_n(b.ZMin)}..{_n(b.ZMax)}'


def _pl(p):
    """'(x, y, z)' and, when turned, ' rot (axis) deg'."""
    r = p.Rotation
    turn = '' if abs(r.Angle) < 1e-9 else f' rot {_pt(r.Axis)} {_n(math.degrees(r.Angle))}°'
    return _pt(p.Base) + turn


def _short(items, cap, every=False):
    """Items joined by ', ', cut to cap with '+N' unless every."""
    items = list(items)
    if every or len(items) <= cap:
        return ', '.join(items)
    return ', '.join(items[:cap]) + f', +{len(items) - cap}'


def _pv(v, every=False):
    """A property value as short text; None for what info() does not print."""
    if isinstance(v, bool):
        return str(v)
    if isinstance(v, (int, float)) or hasattr(v, 'Unit'):
        return _n(v)
    if isinstance(v, str):
        return v if len(v) <= 40 else v[:37] + '...'
    if isinstance(v, App.Vector):
        return _pt(v)
    if isinstance(v, App.Placement):
        return _pl(v)
    if hasattr(v, 'Name') and hasattr(v, 'TypeId'):
        return v.Name
    if isinstance(v, tuple) and len(v) == 2 and hasattr(v[0], 'Name'):      # LinkSub
        subs = [v[1]] if isinstance(v[1], str) else [x for x in (v[1] or []) if x]
        return v[0].Name + (f'[{_short(subs, 4, every)}]' if subs else '')
    if isinstance(v, (list, tuple)) and v and all(_pv(x) is not None for x in v[:3]):
        return '[' + _short((str(_pv(x, every)) for x in v), 6, every) + ']'
    return None


_INFO_SKIP = {'Label', 'Label2', 'Visibility', 'Placement', 'Shape', 'ExpressionEngine', 'Proxy', 'Group', 'Tip',
              'Origin', 'BaseFeature', '_Body', 'AddSubShape', 'SuppressedShape', 'Geometry', 'Constraints',
              'ExternalGeometry', 'ExternalGeo', 'InternalShape', 'FullyConstrained', 'ElementMapVersion',
              'AttachmentSupport', 'MapMode', 'AttachmentOffset', 'MapReversed', 'MapPathParameter', 'AttacherEngine',
              'LinkedObject', 'LinkPlacement', 'LinkTransform', 'cells', 'Material', 'ShapeMaterial',
              'Refine', 'AllowCompound', 'AllowMultiFace', 'AlongSketchNormal', 'Color', 'Uid', 'ShowElement'}


def _props(o, every=False):
    """['Length=10 (params.h)', ...]: the properties that say how o is made, a default-looking
    value (False, 0, empty, the first enum entry) left out; bound expressions in brackets."""
    expr = {k.lstrip('.'): e for k, e in getattr(o, 'ExpressionEngine', [])}
    first = lambda p: p in o.PropertiesList and getattr(o, p) == (o.getEnumerationsOfProperty(p) or [None])[0]
    idle = set()        # values FreeCAD keeps but does not use in this mode
    idle |= {'Length2', 'Type2', 'TaperAngle2', 'Offset2', 'UpToFace2', 'UpToShape2'} if first('SideType') else set()
    idle |= {'Size2'} if first('ChamferType') else set()
    idle |= {'Direction'} if not getattr(o, 'UseCustomVector', False) else set()
    out = []
    for p in o.PropertiesList:
        if p in _INFO_SKIP or p.startswith('_') or (p in idle and p not in expr):
            continue
        try:
            if 'Hidden' in o.getPropertyStatus(p) and p not in expr:
                continue
            v = getattr(o, p)
            enum = o.getEnumerationsOfProperty(p)
        except Exception:
            continue
        if p not in expr:
            if v is None or v is False or (isinstance(v, (list, tuple, str)) and not v):
                continue
            if (isinstance(v, (int, float)) or hasattr(v, 'Unit')) and not isinstance(v, bool) \
                    and abs(float(getattr(v, 'Value', v))) < 1e-12:
                continue
            if enum and v == enum[0]:
                continue
            if (isinstance(v, App.Vector) and v.Length < 1e-12) or (isinstance(v, App.Placement) and v.isIdentity()):
                continue
            if p.startswith('Scale') and v in (1, V(1, 1, 1)):
                continue
        t = _pv(v, every)
        if t is None:
            continue
        out.append(f'{p}={t}' + (f' ({expr.pop(p)})' if p in expr else ''))
        expr.pop(p, None)
    out += [f'{k}=({e})' for k, e in expr.items() if not k.startswith('Constraints.')]
    return out


def _geo(g):
    t = type(g).__name__
    xy = lambda v: f'({_n(v.x)}, {_n(v.y)})'
    if t == 'LineSegment':
        return f'line {xy(g.StartPoint)}-{xy(g.EndPoint)}'
    if t == 'Circle':
        return f'circle {xy(g.Center)} r{_n(g.Radius)}'
    if t == 'ArcOfCircle':
        return (f'arc {xy(g.Center)} r{_n(g.Radius)} '
                f'{_n(math.degrees(g.FirstParameter))}..{_n(math.degrees(g.LastParameter))}°')
    if t == 'Point':
        return f'point ({_n(g.X)}, {_n(g.Y)})'
    return t


_DIMS = ('Distance', 'DistanceX', 'DistanceY', 'Radius', 'Diameter', 'Angle')


def _info_sketch(s, every):
    out = []
    sup = s.AttachmentSupport
    if sup:
        out.append('on ' + ', '.join(o.Name + ('.' + '+'.join(x for x in subs if x) if any(subs) else '')
                                     for o, subs in sup) + f' {s.MapMode}'
                   + ('' if s.AttachmentOffset.isIdentity() else f' offset {_pl(s.AttachmentOffset)}'))
    else:
        out.append('no support')
    g = s.getGlobalPlacement()
    out.append(f'origin {_pt(g.Base)} normal {_pt(g.Rotation.multVec(V(0, 0, 1)))}')
    constr = [i for i in range(s.GeometryCount) if s.getConstruction(i)]
    out.append(f'geo {s.GeometryCount}' + (f' ({len(constr)} construction)' if constr else '')
               + (f', ext {len(s.ExternalGeo) - 2}' if len(getattr(s, 'ExternalGeo', ())) > 2 else '')
               + f', constraints {s.ConstraintCount}, DoF {s.DoF}')
    expr = {k: e for k, e in s.ExpressionEngine}
    dims = []
    for i, c in enumerate(s.Constraints):
        if c.Type in _DIMS and (c.Name or c.Driving):
            val = math.degrees(c.Value) if c.Type == 'Angle' else c.Value
            e = expr.get(f'Constraints.{c.Name}') or expr.get(f'.Constraints.{c.Name}') or expr.get(f'Constraints[{i}]')
            dims.append(f'{c.Name or "c%d" % i}={_n(val)}' + (f' ({e})' if e else '') + ('' if c.Driving else ' ref'))
    if dims:
        out.append('dims: ' + _short(dims, 16, every))
    geo = [f'g{i} {_geo(x)}' + ('*' if i in constr else '') for i, x in enumerate(s.Geometry)]
    geo.sort(key=lambda x: x.endswith('*'))     # the profile first, construction ('*') after it
    if geo:
        out.append('geometry: ' + _short(geo, 12, every))
    users = [f'{o.Name}' + (f'[{_short([x for x in pr[1] if x], 3, every)}]' if any(pr[1]) else '')
             for o, pr in ((o, getattr(o, 'Profile', None)) for o in s.InList) if pr and pr[0] == s]
    if users:
        out.append('profile of: ' + _short(users, 6, every))
    return out


def _joints_of(o):
    """Assembly joints that reference object o, as 'Type Name'."""
    out = []
    for j in o.Document.Objects:
        for n in ('Reference1', 'Reference2'):
            ref = getattr(j, n, None)
            if ref and ref[0] is not None and (ref[0] == o or any(str(x).split('.')[0] == o.Name for x in ref[1] or ())):
                out.append(f'{getattr(j, "JointType", "joint")} {j.Name}')
                break
    return out


def _info_faces(o, kind, every):
    """Faces of one kind with their index: cylinders by diameter and axis, planes by normal.
    'cyl 3.4' keeps one diameter, 'plane Z' the planes across one axis."""
    kind, _, only = kind.partition(' ')
    sh = o.Shape
    name = lambda v: next((s + a for a, u in zip('XYZ', (V(1, 0, 0), V(0, 1, 0), V(0, 0, 1)))
                           for s, k in (('+', 1), ('-', -1)) if (v - u * k).Length < 1e-6), _pt(v))
    groups = {}
    for i, f in enumerate(sh.Faces, 1):
        s = f.Surface
        if kind.startswith('cyl') and s.TypeId == 'Part::GeomCylinder':
            if only and abs(2 * s.Radius - float(only)) > 0.01:
                continue
            ax = V(s.Axis)
            if next((c for c in (ax.z, ax.y, ax.x) if abs(c) > 1e-9), 1) < 0:
                ax = ax * -1                 # one direction per axis line
            b = _bb(f)
            along = max(range(3), key=lambda k: abs(ax[k]))
            lo, hi = ((b.XMin, b.XMax), (b.YMin, b.YMax), (b.ZMin, b.ZMax))[along]
            groups.setdefault((2 * s.Radius, f'Ø{_n(2 * s.Radius)} {name(ax).lstrip("+")}'), []).append(
                f'Face{i} {_pt(s.Center)} {"xyz"[along]} {_n(lo)}..{_n(hi)}')
        elif kind.startswith('plan') and s.TypeId == 'Part::GeomPlane':
            nrm = f.normalAt(0, 0)
            if only and name(nrm).lstrip('+-') != only.upper():
                continue
            groups.setdefault((0, name(nrm)), []).append(f'Face{i} at {_n(f.Vertexes[0].Point.dot(nrm))} A{_n(f.Area)}')
    if not groups:
        return [f'no {kind} {only} faces'.replace('  ', ' ')]
    return [f'{k[1]} x{len(v)}: ' + _short(v, 8, every) for k, v in sorted(groups.items())]


def _lookup(x):
    """(object, 'Face3' or '') for 'Name', a Label, 'Doc#Name', 'Name.Face3': the active
    document first, then the one other open document that has it."""
    if not isinstance(x, str):
        return x, ''
    docname, _, name = x.rpartition('#')
    m = _SUB.fullmatch(name)
    name, sub = (m[1], m[2]) if m else (name, '')
    if docname and docname not in App.listDocuments():
        raise FdmkitError(f'info: no open document {docname}; open: {", ".join(App.listDocuments())}')
    docs = [App.getDocument(docname)] if docname else [_doc()] + [d for d in App.listDocuments().values() if d != _doc()]
    hits = [o for o in (d.getObject(name) or next(iter(d.getObjectsByLabel(name)), None) for d in docs) if o is not None]
    if not hits:
        near = _near(name, [o.Name for o in docs[0].Objects], parts=len(name) > 3)
        raise FdmkitError(f'info: {name} not found in {docs[0].Name}' + (f'; did you mean {", ".join(near)}' if near else ''))
    if hits[0].Document != docs[0] and len(hits) > 1:
        raise FdmkitError(f'info: {name} is in {", ".join(o.Document.Name for o in hits)}; write Doc#{name}')
    return hits[0], sub


def _info_doc(d):
    out = [f'{d.Name}: {os.path.basename(d.FileName) or "no file"}, {len(d.Objects)} objects']
    bodies = _bodies(d)
    if bodies:
        out.append('bodies: ' + _short((f'{b.Name} ({len(b.Group)}) ' + ('no shape' if b.Shape.isNull() else _shape(b.Shape, _vol(b)))
                                        for b in bodies), 12))
    s = _sheet(False, d)
    count = {}
    for o in d.Objects:
        count[o.TypeId] = count.get(o.TypeId, 0) + 1
    parts = [f'{s.Name} {len(_aliases(s))} aliases'] if s else []
    parts += [f'{n} {label}' for t, label in (('Sketcher::SketchObject', 'sketches'), ('App::Link', 'links'),
                                              ('Assembly::AssemblyObject', 'assemblies'), ('TechDraw::DrawPage', 'pages'))
              for n in [count.get(t, 0)] if n]
    fs = _fasteners(d)
    parts += [f'{len(fs)} fasteners'] if fs else []
    out.append(', '.join(parts))
    free = [o.Name for o in d.Objects if o.TypeId == 'Sketcher::SketchObject' and o.DoF]
    bad = [o.Name for o in d.Objects if _bad(o)]
    touched = sum(1 for o in d.Objects if 'Touched' in o.State)
    out += [f'DoF>0: {_short(free, 8)}'] if free else []
    out += [f'in error: {_short(bad, 8)}'] if bad else []
    out += [f'{touched} touched (recompute pending)'] if touched else []
    out += [f'focus {", ".join(_focus[d.Name])}'] if _focus.get(d.Name) else []
    deps = [x.Name for x in d.getDependentDocuments() if x != d]
    out += ['links to: ' + ', '.join(deps)] if deps else []
    other = [n for n in App.listDocuments() if n != d.Name and n not in deps]
    out += ['other open: ' + ', '.join(other)] if other else []
    return ' | '.join(x for x in out if x)


def _info_one(o, sub, faces, every):
    here = o.Document != _doc()
    head = f'{o.Document.Name + "#" if here else ""}{o.Name}' + (f" '{o.Label}'" if o.Label != o.Name else '')
    if sub:
        sh = o.Shape.getElement(sub)
        out = [f'{head}.{sub} {_describe(sh)}', _box(sh)]
        if sh.ShapeType == 'Face':
            out.append(f'A {_n(sh.Area)}, {len(sh.Edges)} edges')
            ax = _axis(sh)
            out += [f'{"normal" if sh.Surface.TypeId == "Part::GeomPlane" else "axis"} {_pt(ax[1])} through {_pt(ax[0])}'] if ax else []
        elif sh.ShapeType == 'Edge':
            out.append(f'L {_n(sh.Length)} {_pt(sh.Vertexes[0].Point)}-{_pt(sh.Vertexes[-1].Point)}')
        return ' | '.join(out)
    kind = o.TypeId.split('::')[1]
    proxy = type(getattr(o, 'Proxy', None)).__name__
    out = [f'{head} {kind}' + (f' ({proxy})' if proxy not in ('NoneType', 'object') else '')]
    body = o.getParentGeoFeatureGroup()
    holders = [p for p in o.InList if o in getattr(p, 'Group', ())]
    # an Assembly lists the members of its folders too: name the innermost container
    grp = next((p for p in holders if not any(q in getattr(p, 'Group', ()) for q in holders if q != p)), None)
    if body is not None and body.TypeId == 'PartDesign::Body':
        g = body.Group
        i = g.index(o) if o in g else -1
        where = f'in {body.Name} #{i + 1}/{len(g)}' if i >= 0 else f'in {body.Name}'
        where += (f' after {g[i - 1].Name}' if i > 0 else '') + (f' before {g[i + 1].Name}' if 0 <= i < len(g) - 1 else '')
        out.append(where + (' TIP' if body.Tip == o else ''))
    elif grp is not None:
        out.append(f'in {grp.Name}')
    flags = [x for x in o.State if x in ('Touched', 'Invalid', 'Error')]
    flags += [o.getStatusString()] if _bad(o) else []
    flags += ['frozen'] if _is_frozen(o) else []
    flags += ['suppressed'] if getattr(o, 'Suppressed', False) else []
    vo = getattr(o, 'ViewObject', None)
    member = body is not None and body.TypeId == 'PartDesign::Body'     # only the Tip of a Body shows anyway
    flags += ['hidden'] if vo is not None and not vo.Visibility and not member and hasattr(o, 'Shape') else []
    out += [', '.join(dict.fromkeys(flags))] if flags else []
    if o.TypeId == 'PartDesign::Body':
        out.append(f'tip {o.Tip.Name if o.Tip else None}, {len(o.Group)} in tree')
    lk = getattr(o, 'LinkedObject', None) if o.TypeId == 'App::Link' else None
    if lk is not None:
        out.append(f'-> {lk.Document.Name + "#" if lk.Document != o.Document else ""}{lk.Name}')
    sh = getattr(o, 'Shape', None)
    if sh is not None and not sh.isNull() and o.TypeId != 'Sketcher::SketchObject' and not o.TypeId.startswith('App::Origin') \
            and o.TypeId not in ('App::Plane', 'App::Line', 'App::Point'):
        w = _world_shape(o)
        n = len(sh.Solids)
        text = f'V {_n(sh.Volume)}' if n else f'A {_n(sh.Area)}' if sh.Faces else f'L {_n(sh.Length)}'
        base = getattr(o, 'BaseFeature', None)
        if n and base is not None and o.TypeId.startswith('PartDesign::') and not base.Shape.isNull():
            text += f' (dV {_n(sh.Volume - base.Shape.Volume)})'
        out.append(text + f' bb {_box(w)}' + (f', {n} solids' if n != 1 and n else ''))
        tool = getattr(o, 'AddSubShape', None)
        if tool is not None and not tool.isNull() and body is not None:
            t = Part.Shape(tool)        # stored in the feature's own frame
            t.Placement = _frame(o).multiply(o.Placement).multiply(t.Placement)
            out.append(f'tool bb {_box(t)}')
    if hasattr(o, 'Placement') and not (member and o.TypeId.startswith('PartDesign::')) \
            and o.TypeId != 'Sketcher::SketchObject':
        f = _frame(o)
        if not o.Placement.isIdentity() or not f.isIdentity():
            out.append(f'at {_pl(o.Placement)}' + ('' if f.isIdentity() else f', in the document {_pl(f.multiply(o.Placement))}'))
    if o.TypeId == 'Sketcher::SketchObject':
        out += _info_sketch(o, every)
    elif o.TypeId == 'Spreadsheet::Sheet':
        out.append(f'{len(_aliases(o))} aliases, P() lists them')
    else:
        sup = getattr(o, 'AttachmentSupport', None)
        if sup:
            out.append('on ' + ', '.join(x.Name + ('.' + '+'.join(s for s in subs if s) if any(subs) else '') for x, subs in sup)
                       + f' {o.MapMode}' + ('' if o.AttachmentOffset.isIdentity() else f' offset {_pl(o.AttachmentOffset)}'))
        props = _props(o, every)
        out += [_short(props, 14, every)] if props else []
    joints = _joints_of(o) if o.TypeId in ('App::Link', 'PartDesign::Body', 'Part::FeaturePython', 'Part::Feature') else []
    out += ['joints: ' + _short(joints, 6, every)] if joints else []
    if o.TypeId not in ('Sketcher::SketchObject', 'Spreadsheet::Sheet'):
        users = [x.Name for x in o.InList if x not in (body, grp) and o not in getattr(x, 'Group', ())
                 and not x.TypeId.startswith('App::Origin') and not any(j.endswith(' ' + x.Name) for j in joints)]
        out += ['used by: ' + _short(dict.fromkeys(users), 8, every)] if users else []
    if faces:
        if sh is None or sh.isNull():
            raise FdmkitError(f'info: {o.Name} has no shape to list faces of')
        out += _info_faces(o, faces, every)
    return ' | '.join(out)


def info(*names, faces=None, every=False):
    """What reads usually ask, in one line per object and without changing anything.
    info() = the active document: Bodies with volume and size, counts, sketches not at DoF 0,
    objects in error, pending recompute, linked and other open documents.
    info('Box', 'pad', 's_out', 'BoxLink', 'Other#Lid') = type and place in the tree, state,
    volume (dV = what the feature added), bounding box in the document frame, the cut or added
    tool's box, placement, attachment, the non-default properties with their expressions, a
    sketch's support, dimensions and geometry, a link's source and joints, who uses it.
    info('pad.Face6') = one face or edge. faces='cyl'|'plane' lists the object's cylinders (by
    diameter and axis) or planes (by normal) with their FaceN, in the object's own frame;
    'cyl 3.4' = that diameter only, 'plane Z' = the planes across Z.
    Long lists are cut ('+N'); every=True prints them whole."""
    if faces is not None and not str(faces).startswith(('cyl', 'plan')):
        raise FdmkitError("info: faces='cyl' or 'plane'")
    if not names:
        return _info_doc(_doc())
    return ' || '.join(_info_one(*_lookup(x), faces, every) for x in names)


def _density(o):
    """g/cm³ of the object's (or its linked object's) material; None for FreeCAD's 'Default'."""
    for x in (o, getattr(o, 'LinkedObject', None)):
        m = getattr(x, 'ShapeMaterial', None)
        if m is not None and m.Name != 'Default' and m.PhysicalProperties.get('Density'):
            q = App.Units.Quantity(m.PhysicalProperties['Density']).getValueAs('g/cm^3')
            return float(getattr(q, 'Value', q))
    return None


def mass(*objs, density=None):
    """Volume, mass, centre of gravity and principal moments of Bodies, Links or shapes (the
    Std_MassProperties numbers, which only exist in its task panel). density (g/cm³) overrides
    the materials; without either only volume and CoG. Coordinates in each object's parent frame."""
    d = _doc()
    objs = [_obj(o) for o in objs] or _bodies(d)
    out, tot_m, tot_v, mom = [], 0.0, 0.0, V()
    for o in objs:
        solids = o.Shape.Solids
        if not solids:
            raise FdmkitError(f'mass: {o.Name} has no solid')
        v = sum(s.Volume for s in solids)
        cog = sum((s.CenterOfMass * s.Volume for s in solids), V()) * (1 / v)
        rho = density if density is not None else _density(o)
        line = f'{o.Name}: V {v:.4g} mm³ CoG ({cog.x:.4g}, {cog.y:.4g}, {cog.z:.4g})'
        if rho is not None:
            m = v * rho / 1000                                  # g
            line += f' m {m:.4g} g ({rho:g} g/cm³)'
            if len(solids) == 1:                                # mm^5 × g/mm³ → kg·mm²
                i1, i2, i3 = solids[0].PrincipalProperties['Moments']
                line += f' I {i1 * rho / 1e6:.4g}/{i2 * rho / 1e6:.4g}/{i3 * rho / 1e6:.4g} kg·mm²'
            tot_m += m
            mom += cog * m
        tot_v += v
        out.append(line)
    if len(objs) > 1 and tot_m:
        c = mom * (1 / tot_m)
        out.append(f'total: V {tot_v:.4g} mm³ m {tot_m:.4g} g CoG ({c.x:.4g}, {c.y:.4g}, {c.z:.4g})')
    return 'mass: ' + ' | '.join(out)


def reopen(hidden=False):
    """Save, close and reopen the active document, then recompute it."""
    d = _doc()
    fn = d.FileName
    if not fn:
        raise FdmkitError('reopen: the document has no file')
    users = []
    for x in App.listDocuments().values():
        try:
            if x.Name != d.Name and d.Name in [y.Name for y in x.getDependentDocuments()]:
                users.append(x.Name)
        except Exception:
            pass
    if users:   # closing a linked source under its dependents crashed FreeCAD three times (KNOWN_ISSUES)
        raise FdmkitError(f'reopen: {d.Name} is linked from {", ".join(users)}; '
                          'save and cold-open the top document instead')
    d.save()
    App.closeDocument(d.Name)
    nd = App.openDocument(fn, hidden)
    App.setActiveDocument(nd.Name)
    nd.recompute()
    bad = [o.Name for o in nd.Objects if _bad(o)]
    return f'reopen: OK {nd.Name}' + (', errors ' + ','.join(bad) if bad else '')


# ---------------------------------------------------------------- links and assembly
_LINK_ARRAYS = {'linear': 'Part::LinkArrayLinear', 'polar': 'Part::LinkArrayPolar',
                'path': 'Part::LinkArrayPath', 'point': 'Part::LinkArrayPoint'}


def link_array(source, kind, count=None, step=None, axis=None, angle=360, path=None,
               points=None, into=None, name=None):
    """Part link array (26.3): instances of source as App::Link elements, no copied geometry;
    Assembly joints can attach to any instance. linear: count, step apart along axis; polar:
    count over angle about axis; path: count along path ('sketch.Edge1'); point: at the points
    of a sketch. axis 'X'|'Y'|'Z' of the source's Origin, or an edge or datum line.
    into = Assembly or App::Part to hold it (default: the document root)."""
    if kind not in _LINK_ARRAYS:
        raise FdmkitError(f"link_array: kind {', '.join(_LINK_ARRAYS)}")
    d = _doc()
    src = _obj(source)
    if name:
        _free(name)
    holder = src if hasattr(src, 'Origin') else None
    if axis in _ORIGIN and holder is None:
        raise FdmkitError(f'link_array: {src.Name} has no Origin; give an edge or datum line')
    f = d.addObject(_LINK_ARRAYS[kind], name or f'{kind}_array')
    f.LinkedObject = src
    if kind in ('linear', 'polar'):
        if not isinstance(count, int) or count < 2 or axis is None:
            raise FdmkitError(f'link_array {kind}: count >= 2 and axis needed')
        f.Occurrences = count
        if kind == 'linear':
            if step is None:
                raise FdmkitError('link_array linear: step needed')
            f.Direction = _ref(axis, holder)
            f.Mode = 'Spacing'
            _setq(f, 'Offset', step)                # Spacing mode: Offset = distance between instances
        else:
            f.Axis = _ref(axis, holder)
            _setq(f, 'Angle', angle)
    elif kind == 'path':
        if path is None or not isinstance(count, int) or count < 1:
            raise FdmkitError('link_array path: path and an integer count >= 1 needed')
        f.Path = _ref(path)
        f.Count = count
        f.RelativeToFirst = True
    else:
        if points is None:
            raise FdmkitError('link_array point: points needed')
        f.PointObject = _ref(points)
        f.RelativeToFirst = True
    if into:
        _obj(into).addObject(f)
    _rc(d)
    if _bad(f) or f.ElementCount < 1:
        raise FdmkitError(f'{f.Name}: {f.getStatusString()} elements {f.ElementCount}')
    bb = _bb(f.Shape)
    return f'{f.Name}: OK {f.ElementCount} links of {src.Name} bb {bb.XLength:.1f}x{bb.YLength:.1f}x{bb.ZLength:.1f}'


def _assembly_of(objs, who):
    asm = next((p for p in objs[0].InList if p.TypeId == 'Assembly::AssemblyObject'), None)
    if asm is None or any(asm not in o.InList for o in objs):
        raise FdmkitError(f'{who}: parts must sit directly in one Assembly')
    return asm


def rigid_group(*parts, name=None):
    """Assembly Rigid Group joint (26.3): the parts (Links of one Assembly) keep their relative
    placements and move as one; replaces chains of Fixed joints."""
    import JointObject
    import UtilsAssembly
    objs = [_obj(p) for p in parts]
    if len(objs) < 2:
        raise FdmkitError('rigid_group: at least 2 parts')
    asm = _assembly_of(objs, 'rigid_group')
    if name:
        _free(name)
    j = UtilsAssembly.getJointGroup(asm).newObject('App::FeaturePython', name or 'RigidGroupJoint')
    JointObject.RigidGroupJoint(j, objs)
    if App.GuiUp and j.ViewObject:
        JointObject.ViewProviderRigidGroupJoint(j.ViewObject)
    _rc(j.Document)
    if _bad(j):
        raise FdmkitError(f'{j.Name}: {j.getStatusString()}')
    return f'{j.Name}: OK {len(objs)} parts in {asm.Name}'


def _the_assembly(assembly):
    if assembly:
        return _obj(assembly)
    asms = [o for o in _doc().Objects if o.TypeId == 'Assembly::AssemblyObject']
    if len(asms) != 1:
        raise FdmkitError(f'{len(asms)} assemblies: name one with assembly=')
    return asms[0]


def snapshot(name, assembly=None):
    """Assembly Snapshot (26.3): store placements and visibility of the Assembly's movable parts
    under name (a state such as 'open'/'locked'); called again with the same name it re-captures."""
    import CommandCreateSnapshot as Snap
    import UtilsAssembly
    asm = _the_assembly(assembly)
    s = _doc().getObject(name)
    if s is None:
        _free(name)
        s = UtilsAssembly.getSnapshotGroup(asm).newObject('App::FeaturePython', name)
        Snap.Snapshot(s)
        if App.GuiUp and s.ViewObject:
            Snap.ViewProviderSnapshot(s.ViewObject)
    elif getattr(getattr(s, 'Proxy', None), 'captureState', None) is None:
        raise FdmkitError(f'{name}: not a snapshot')
    else:
        s.Proxy.captureState(s)
    return f'{s.Name}: OK {len(s.Components)} parts of {asm.Name}'


def snapshot_restore(name, solve=True):
    """Put the Assembly back into a stored snapshot; solve=True re-solves the joints after it
    (joints win over the stored placements of jointed parts)."""
    s = _obj(name)
    if getattr(getattr(s, 'Proxy', None), 'restoreState', None) is None:
        raise FdmkitError(f'{name}: not a snapshot')
    s.SolveOnActivation = solve
    s.Proxy.restoreState(s)
    return f'{s.Name}: restored {len(s.Components)} parts'


# ---------------------------------------------------------------- speed
_focus = globals().get('_focus', {})   # doc Name (a Uid survives Save As and file copies) -> list of Body names whose recompute is enough


def _focus_objs(d):
    """Objects to recompute and check under focus(): params, the focused Bodies and the active
    one, and new top-level objects (link arrays); None when focus is off."""
    names = _focus.get(d.Name)
    if not names:
        return None
    try:
        names = list(dict.fromkeys(names + [_body(d).Name]))
    except FdmkitError:
        pass
    objs = [d.getObject(PARAMS)] if d.getObject(PARAMS) else []
    for n in names:
        b = d.getObject(n)
        if b is None:
            continue
        objs.append(b)
        objs.extend(o for o in getattr(b, 'Group', []) if not o.TypeId.startswith('App::'))
    objs.extend(o for o in d.Objects if 'Touched' in o.State and o not in objs
                and o.getParentGeoFeatureGroup() is None and not o.TypeId.startswith('Assembly::'))
    return objs


def _rc(d):
    """Recompute only the focused Bodies (and the params sheet) when focus() is set,
    else the whole document. A full recompute also re-solves every Assembly."""
    objs = _focus_objs(d)
    if objs is None:
        d.recompute()
    else:
        d.recompute(objs)


def _marks(d):
    """(names of the Touched objects, names of the objects in error) of a document."""
    t, b = set(), set()
    for o in d.Objects:
        s = o.State
        if 'Touched' in s:
            t.add(o.Name)
        if 'Invalid' in s or 'Error' in s:
            b.add(o.Name)
    return t, b


# Objects that are whole again once their properties are back. Anything else (TechDraw views keep
# their drawing outside the properties, CAM, FEM, Mesh) is left Touched for a recompute.
_SETTLE = ('PartDesign::', 'Part::', 'Sketcher::', 'Spreadsheet::', 'App::', 'Assembly::')


def _settle(d, marks, changed=True):
    """Clear the recompute debt of a rollback; marks = _marks(d) from before the reverted edits.
    abortTransaction()/undo() put every property back, shapes included, but leave each restored
    object Touched, so the next recompute would rebuild them all (MotorHousing: 54 s, this
    way 0.2 s). A restored sheet is re-evaluated alone (its cells stay dirty inside the
    PropertySheet and a dirty sheet enforces every user of its aliases), an object whose error
    of the reverted state stuck (no property holds it) is re-run alone, a restored sketch is
    solved (DoF is solver state), the rest is purged. What was Touched or in error before
    stays so, also where a recompute inside the call had cleared it. False if something is
    left for a recompute."""
    t0, b0 = marks
    objs = d.Objects
    try:
        for o in objs:
            if o.TypeId == 'Spreadsheet::Sheet' and o.Name not in t0 and 'Touched' in o.State:
                o.recompute()
        for o in objs:
            if o.Name not in b0 and _bad(o) and not _is_frozen(o):
                o.recompute()
    except Exception:
        pass        # whatever stays Touched or in error goes to the caller's recompute
    clean = True
    for o in objs:
        s = o.State
        bad = 'Invalid' in s or 'Error' in s
        if o.Name in t0 or (o.Name in b0 and not bad):
            if 'Touched' not in s:
                o.touch()
            continue
        if changed and o.TypeId.startswith('TechDraw::DrawView'):
            o.touch()       # redrawn in the reverted state without any property of its own changing
            clean = False
        elif 'Touched' in s:
            if (bad and o.Name not in b0) or not o.TypeId.startswith(_SETTLE):
                clean = False
                continue
            if o.TypeId == 'Sketcher::SketchObject':
                try:
                    o.solve()
                except Exception:
                    clean = False
                    continue
            o.purgeTouched()
    return clean


def _rebook():
    """Book the batch's transaction again in the documents that have none (after an abort or a
    commit inside the call), so that later steps stay covered by the rollback and by '?'."""
    name = _batch['name']
    if name is None:
        return
    for x in App.listDocuments().values():
        if not x.HasPendingTransaction and not x.getBookedTransactionID():
            x.openTransaction(name)


def _scope(d):
    """Objects whose state matters now: the focused Bodies (+ params), else all."""
    objs = _focus_objs(d)
    return list(d.Objects) if objs is None else objs


def _fix_joint_refs(d):
    """Assembly joints that lost their element ('?FaceN') after a part change. A joint with
    Detach{n} (explicit placement) only needs a valid element: point it at Face1. Any other
    joint would jump to the part origin, so it is left broken and reported."""
    fixed, lost = 0, []
    for o in d.Objects:
        for n in ('1', '2'):
            ref = getattr(o, 'Reference' + n, None)
            if not (ref and ref[0] and ref[1] and any(str(x).startswith('?') or '.?' in str(x) for x in ref[1])):
                continue
            if getattr(o, 'Detach' + n, False):
                setattr(o, 'Reference' + n, (ref[0], ['Face1']))
                fixed += 1
            else:
                lost.append(f'{o.Name}.Reference{n} {ref[1][0]}')
    return fixed, lost


def _show_tips(d):
    """In every Body show only the Tip feature; hide other features and sketches
    (a feature inserted mid-tree otherwise stays visible and hides later cuts)."""
    for b in d.Objects:
        if b.TypeId != 'PartDesign::Body':
            continue
        for o in b.Group:
            vo = getattr(o, 'ViewObject', None)
            if vo is None or o.TypeId.startswith('App::'):
                continue
            want = o == b.Tip
            if vo.Visibility != want:
                vo.Visibility = want


def focus(*bodies):
    """focus('Carriage') - recompute only these Bodies (+ params) until full().
    Use while editing parts of a big document with an Assembly."""
    d = _doc()
    miss = [n for n in bodies if d.getObject(n) is None]
    if miss:
        raise FdmkitError(f'focus: no {miss}')
    _focus[d.Name] = list(bodies)
    return f'focus: {", ".join(bodies) or "off"}'


def full():
    """Leave focus, recompute everything and solve every Assembly once."""
    d = _doc()
    _focus.pop(d.Name, None)
    for n in [n for n in _focus if n not in App.listDocuments()]:
        del _focus[n]
    d.recompute()
    fixed, lost = _fix_joint_refs(d)
    if fixed:
        d.recompute()
    _show_tips(d)
    out = []
    for a in d.Objects:
        if a.TypeId == 'Assembly::AssemblyObject' and hasattr(a, 'solve'):
            out.append(f'{a.Name} solve {a.solve()}')
    d.recompute()
    bad = [o.Name for o in d.Objects if _bad(o)]
    if fixed:
        out.append(f'{fixed} detached joint refs -> Face1')
    if lost:
        out.append('lost joint refs ' + ', '.join(lost))
    r = 'full: ' + ('; '.join(out) or 'no assembly') + (f'; invalid {bad}' if bad else '' if lost else '; OK')
    # focus is per document: a source left focused keeps stale Bodies that every check passes
    return r + (f'; focus still on in {", ".join(_focus)}: activate it and run full() there' if _focus else '')


def _toggle_freeze(names, want):
    d = _doc()
    objs = []
    for n in names:
        o = d.getObject(n)
        if o is None:
            raise FdmkitError(f'freeze: no {n}')
        objs.append(o)
        objs.extend(x for x in getattr(o, 'Group', []) if not x.TypeId.startswith('App::'))
    return _set_frozen(objs, want)


def freeze(*names):
    """freeze('Tray', 'StandAssembly') - Std_ToggleFreeze: skip heavy objects in recomputes."""
    return f'freeze: {_toggle_freeze(names, True)} objects'


def thaw(*names):
    """thaw(...) - undo freeze()."""
    return f'thaw: {_toggle_freeze(names, False)} objects'


# Objects that carry no geometry to recompute; freeze_all() leaves them alone so
# link placements (animations) and group membership keep working.
_NO_FREEZE = ('App::Link', 'App::Part', 'App::DocumentObjectGroup',
              'App::DocumentObjectGroupPython', 'App::Origin', 'App::Line',
              'App::Plane', 'App::Point')


# The Freeze bit is no property: FreeCAD shows it only in getStatusString(), which prints the
# error text instead for an object in Error, and no transaction records it.
_kit_frozen = globals().get('_kit_frozen', {})    # doc name -> names of the objects the kit froze
_freeze_log = []    # (objects, want) toggles of the running call, undone when it is rolled back


def _is_frozen(o):
    return 'Freezed' in o.getStatusString() or (_bad(o) and o.Name in _kit_frozen.get(o.Document.Name, ()))


def _set_frozen(objs, want, log=True):
    import FreeCADGui as Gui
    objs = [o for o in objs if _is_frozen(o) != want]
    if objs:
        Gui.Selection.clearSelection()
        for o in objs:
            Gui.Selection.addSelection(o)
        Gui.runCommand('Std_ToggleFreeze', 0)   # commits the pending transaction: run() books a new one
        Gui.Selection.clearSelection()
        for o in objs:
            names = _kit_frozen.setdefault(o.Document.Name, set())
            names.add(o.Name) if want else names.discard(o.Name)
        if log:
            _freeze_log.append((objs, want))
    return len(objs)


def freeze_all():
    """Freeze every object except links, parts and groups: a forced recompute (i10g ends
    every render with one) then takes milliseconds and the Assembly solver cannot pull
    moved links back. Undo with thaw_all(), then full()."""
    d = _doc()
    n = _set_frozen([o for o in d.Objects if o.TypeId not in _NO_FREEZE], True)
    return f'freeze_all: {n} objects'


def thaw_all():
    """Thaw every frozen object of the document (marks them touched: run full() next)."""
    d = _doc()
    n = _set_frozen([o for o in d.Objects if _is_frozen(o)], False)
    return f'thaw_all: {n} objects'


def i10g_video(delay_ms=300):
    """Render the document's i10g Animation to its OutputFilename without blocking the RPC.
    Drops hidden objects from every step (i10g would show hidden links with transparency 1,
    leaving their edges floating) and checks the FreeCAD 26 ShapeAppearance patch.
    Prepare first: steps recorded, camera set, freeze_all(). Wait for ffmpeg to exit."""
    d = _doc()
    a = d.getObject('Animation')
    if a is None or not a.Group:
        raise FdmkitError('i10g_video: no Animation with steps in this document')
    try:
        from freecad.i10g import i10g
    except ImportError:
        raise FdmkitError('i10g_video: Inbetweening (i10g) is not installed') from None
    if not hasattr(i10g, 'getShapeMaterial'):
        raise FdmkitError('i10g_video: i10g lacks the FreeCAD 26 ShapeAppearance patch '
                          '(getShapeMaterial/setShapeMaterial, rules.md "Animations")')
    hidden = {o.Name for o in d.Objects if o.TypeId == 'App::Link' and not o.Visibility}
    pruned = 0
    for s in a.Group:
        st = s.DocState
        drop = hidden.intersection(st)
        if drop:
            for n in drop:
                st.pop(n)
            s.DocState = st
            pruned += len(drop)
    anim = i10g.Animation.getInstance()
    i10g.STATE['animation'] = anim
    from PySide import QtCore
    QtCore.QTimer.singleShot(int(delay_ms), anim.video)
    res = a.CustomResolution or a.Resolution
    return (f'i10g_video: {len(a.Group)} steps, {anim.getTotalFrames()} frames {res} '
            f'@{a.FPS} -> {a.OutputFilename}; {pruned} hidden entries dropped')


# ---------------------------------------------------------------- FreeCAD report
LOG_DIR = os.path.expanduser('~/Library/Logs/fdmkit')
_ERR_ENTRY = re.compile(r'Traceback|Error|Exception|Segmentation fault|Assertion|failed')
_STAMP = re.compile(r'^\d\d:\d\d:\d\d\s')
_report = globals().get('_report') or {'seen': 0, 'pending': [], 'w': None}     # seen = closed text blocks already scanned


def _report_widget():
    """The Report view QTextEdit (cached; looked up again once Qt deleted it)."""
    w = _report.get('w')
    try:
        if w is not None and w.objectName():
            return w
    except RuntimeError:
        pass
    import FreeCADGui as Gui
    from PySide import QtWidgets
    w = _report['w'] = Gui.getMainWindow().findChild(QtWidgets.QTextEdit, 'Report view')
    return w


def _report_lines():
    """Lines added to the GUI Report view since the last call (a cleared view starts over);
    [] without a GUI. Reads only the new text blocks: the view is unbounded (256 MB seen)."""
    if not App.GuiUp:
        return []
    w = _report_widget()
    if w is None:
        return []
    from PySide import QtGui
    doc = w.document()
    last = doc.blockCount() - 1         # the last block is the line still open
    start = _report['seen'] if _report['seen'] <= last else 0
    _report['seen'] = last
    if start >= last:
        return []
    cur = QtGui.QTextCursor(doc.findBlockByNumber(start))
    cur.movePosition(QtGui.QTextCursor.End, QtGui.QTextCursor.KeepAnchor)
    return cur.selectedText().split('\u2029')[:-1]


def _report_scan():
    """Error entries added to the Report view since the last scan (a cleared view starts over).
    They are kept for errors() and appended to LOG_DIR/freecad.log."""
    try:
        lines = _report_lines()
    except Exception:
        return []
    entries = []
    for ln in lines:
        if _STAMP.match(ln) or not entries:
            entries.append([ln])
        else:
            entries[-1].append(ln)
    new = []
    for entry in entries:
        cut = next((i for i, x in enumerate(entry) if x.strip() == '--- code ---'), None)
        e = entry[:cut] if cut else entry      # the RPC server echoes the failing code after its error
        if not _ERR_ENTRY.search(' '.join(e)) or 'GUI_DISPATCH_STUCK' in ' '.join(e):
            continue        # the addon's note on a call that outran its timeout: the caller got it as RPC ERR
        last = next((x.strip() for x in reversed(e) if x.strip()), '')
        head = e[0].strip()
        new.append(head if last == head else f'{head} … {last}')
    if new:
        _report['pending'] += new
        try:
            os.makedirs(LOG_DIR, exist_ok=True)
            with open(os.path.join(LOG_DIR, 'freecad.log'), 'a', encoding='utf-8') as f:
                f.write(''.join(f'{time.strftime("%Y-%m-%d")} {x}\n' for x in new))
        except OSError:
            pass
    return new


def errors(keep=False):
    """New errors and tracebacks in FreeCAD's Report view since the last errors() (addons,
    recomputes, the GUI, the RPC server): one line, repeated messages counted. keep=True
    leaves them pending. All of them are also in ~/Library/Logs/fdmkit/freecad.log."""
    _report_scan()
    got = list(_report['pending'])
    if not keep:
        _report['pending'] = []
    if not got:
        return 'errors: none'
    count = {}
    for x in got:
        key = _STAMP.sub('', x).strip()
        count[key] = count.get(key, 0) + 1
    return f'errors: {len(got)} | ' + ' | '.join(f'{k[:220]}' + (f' ×{n}' if n > 1 else '') for k, n in count.items())


# ---------------------------------------------------------------- save
_batch = {'mode': None, 'name': None, 'ns': None}   # 'write' | 'read' and the transaction name while run() executes a batch
_save_after = []            # names of the documents save() asked for in the running batch


def save(*names, frozen=False):
    """Save the active document or the named open ones. Inside a batch the files are written
    after the batch committed, so a step that fails later leaves them untouched. A document
    with frozen objects is refused (the Freeze bit goes into the file) unless frozen=True."""
    if _batch['mode'] == 'read':
        raise FdmkitError("save: not in a '?' call (its changes are discarded)")
    docs = [App.getDocument(n) if n in App.listDocuments() else None for n in names] if names else [_doc()]
    miss = [n for n, x in zip(names, docs) if x is None]
    if miss:
        raise FdmkitError(f'save: no open document {", ".join(miss)}')
    for x in docs:
        if not x.FileName:
            raise FdmkitError(f'save: {x.Name} has no file; App.getDocument({x.Name!r}).saveAs(path) first')
        if not frozen and any(_is_frozen(o) for o in x.Objects):
            raise FdmkitError(f'save: {x.Name} has frozen objects; thaw() + full() first or save(frozen=True)')
    if _batch['mode'] == 'write':
        _save_after.extend(x.Name for x in docs)
    else:
        for x in docs:
            x.save()
    return 'save: ' + ', '.join(x.Name for x in docs)


def export(path, *objs, tolerance=0.01):
    """Write Bodies or features to path: .step/.stp (exact) or .stl/.3mf (mesh within tolerance
    mm). A feature exports the part as it was at that point of its history; default the active
    Body. Changes nothing in the document."""
    path = os.path.expanduser(str(path))
    ext = os.path.splitext(path)[1].lower()
    if ext not in ('.step', '.stp', '.stl', '.3mf'):
        raise FdmkitError(f'export: {ext or "no extension"}: expected .step, .stp, .stl or .3mf')
    if not os.path.isabs(path) or not os.path.isdir(os.path.dirname(path)):
        raise FdmkitError(f'export: {path}: absolute path in an existing folder needed')
    os_ = [_obj(o) for o in objs] or [_body()]
    for o in os_:
        sh = getattr(o, 'Shape', None)
        if sh is None or sh.isNull() or not sh.Solids:
            raise FdmkitError(f'export: {o.Name} has no solid')
    if ext in ('.step', '.stp'):
        import Import
        Import.export(os_, path)
    else:
        import Mesh
        Mesh.export(os_, path, float(tolerance))
    if not os.path.isfile(path) or not os.path.getsize(path):
        raise FdmkitError(f'export: {path} was not written')
    what = ', '.join(f'{o.Name} ' + _shape(o.Shape) for o in os_)
    return f'export: {path} {os.path.getsize(path)} bytes; {what}'


# ---------------------------------------------------------------- input lock
# While a call runs and for LockHold seconds after it the user's mouse and keyboard are kept
# away from FreeCAD: a click or a shortcut between two calls of one job changes the selection,
# the active Body or document, enters edit mode or starts a command inside the kit's
# transaction, and a held mouse button or an open menu stops the RPC queue.
LOCK_HOLD_S = 30
_LOCK_TEXT = 'fdmkit: AI at work, input locked (Esc or click here to unlock)'


def _lock_hold():
    """Seconds the lock outlives a call; 0 = only while the call runs; < 0 = lock off."""
    return App.ParamGet(_PREF).GetInt('LockHold', LOCK_HOLD_S)


def _lock_new():
    """The lock object (a QObject event filter); made on the GUI thread, kept on App."""
    from PySide import QtCore, QtWidgets
    E, QApp = QtCore.QEvent, QtWidgets.QApplication
    user = {getattr(E, n) for n in (
        'MouseButtonPress', 'MouseButtonRelease', 'MouseButtonDblClick', 'MouseMove', 'Wheel',
        'KeyPress', 'KeyRelease', 'ContextMenu', 'TabletPress', 'TabletMove', 'TabletRelease',
        'TouchBegin', 'TouchUpdate', 'TouchEnd', 'NativeGesture', 'DragEnter', 'DragMove', 'Drop',
        'Close') if hasattr(E, n)}

    class Lock(QtCore.QObject):
        def __init__(self):
            super().__init__()
            self.on, self.depth, self.button, self.menus, self.cursor = False, 0, None, [], False
            self.timer = QtCore.QTimer(self)
            self.timer.setSingleShot(True)
            self.timer.timeout.connect(self.release)

        def eventFilter(self, obj, ev):
            try:
                t = ev.type()
                if t == E.Shortcut:     # goes to its QAction or QShortcut, not to a widget
                    pass
                elif t not in user or not ev.spontaneous():
                    return False        # paints, timers, and the events the kit's own calls send
                elif not obj.isWidgetType() or obj is self.button:
                    return False        # the QWindow copy of an input event; its widget copy follows
                if QApp.activeModalWidget() is not None or QApp.activePopupWidget() is not None:
                    return False        # a dialog must stay answerable: it blocks the RPC queue
                if t == E.KeyPress and ev.key() == QtCore.Qt.Key_Escape:
                    self.release()
                return True
            except Exception:
                return False

        def engage(self):
            self.depth += 1
            self.timer.stop()
            if self.on:
                return
            self.on = True
            app = QApp.instance()
            app.installEventFilter(self)
            try:
                import FreeCADGui as Gui
                mw = Gui.getMainWindow()
                self.menus = [a for a in mw.menuBar().actions() if a.isEnabled()]
                for a in self.menus:        # the macOS menu bar is native: no Qt event to filter
                    a.setEnabled(False)
                self.button = QtWidgets.QPushButton(_LOCK_TEXT)
                self.button.setFlat(True)
                self.button.setStyleSheet('QPushButton {background: #e8590c; color: white; font-weight: bold;'
                                          ' border: none; border-radius: 3px; padding: 1px 8px;}')
                self.button.clicked.connect(self.release)
                mw.statusBar().addPermanentWidget(self.button)
                app.setOverrideCursor(QtCore.Qt.BusyCursor)
                self.cursor = True
            except Exception:
                pass

        def arm(self, hold):
            self.depth = max(0, self.depth - 1)
            if self.depth or not self.on:
                return
            if hold > 0:
                self.timer.start(int(hold * 1000))
            else:
                self.release()

        def release(self):
            self.timer.stop()
            if not self.on:
                return
            self.on = False
            app = QApp.instance()
            if app is not None:
                app.removeEventFilter(self)
                if self.cursor:
                    app.restoreOverrideCursor()
            self.cursor = False
            for a in self.menus:
                try:
                    a.setEnabled(True)
                except RuntimeError:        # a workbench switch rebuilt the menu bar
                    pass
            self.menus = []
            b, self.button = self.button, None
            try:
                if b is not None:
                    b.hide()
                    b.deleteLater()
            except RuntimeError:
                pass

    return Lock()


def _lock_obj(create=False):
    if not App.GuiUp:
        return None
    lk = getattr(App, '_fdmkit_lock', None)
    if lk is None and create:
        from PySide import QtCore
        app = QtCore.QCoreApplication.instance()
        if app is None or QtCore.QThread.currentThread() != app.thread():
            return None
        lk = App._fdmkit_lock = _lock_new()
    return lk


def _lock_engage():
    try:
        if _lock_hold() >= 0:
            lk = _lock_obj(True)
            if lk is not None:
                lk.engage()
    except Exception:       # the lock is a convenience: it never fails a call
        pass


def _lock_arm():
    try:
        lk = _lock_obj()
        if lk is not None:
            lk.arm(_lock_hold())
    except Exception:
        pass


def lock(hold=None):
    """lock() reports; lock(20) keeps the user's mouse and keyboard out of FreeCAD while a call
    runs and for 20 s after it (default 30; the user unlocks with Esc or the status bar button);
    lock(0) = only while a call runs; lock(False) = never."""
    p = App.ParamGet(_PREF)
    if hold is not None:
        if hold is not False and (isinstance(hold, bool) or not isinstance(hold, (int, float)) or hold < 0):
            raise FdmkitError('lock: seconds >= 0, or False')
        p.SetInt('LockHold', -1 if hold is False else int(hold))
        lk = _lock_obj()
        if hold is False and lk is not None:
            lk.depth = 0
            lk.release()
    h = _lock_hold()
    return 'lock: ' + ('off' if h < 0 else f'during a call + {h} s after it' if h else 'only during a call')


# ---------------------------------------------------------------- entry
AUTOSAVE_S = 300
_saved = globals().get('_saved', {})         # doc name -> time of its last save (any save, see _XLinkObserver)
_dirty = globals().get('_dirty', set())      # names of documents changed by a call since their last save
_rolled_back = globals().get('_rolled_back', {})   # doc name -> True after a call that was rolled back (see undo())


def _autosave(d):
    """Save a document that has a file at most every AUTOSAVE_S seconds, only after a call
    changed it and never while objects are frozen (the Freeze bit would go into the file)."""
    now = time.time()
    if (not d.FileName or d.Name not in _dirty
            or now - _saved.setdefault(d.Name, now) < AUTOSAVE_S
            or any(_is_frozen(o) for o in d.Objects)):
        return
    d.save()
    _saved[d.Name] = now
    _dirty.discard(d.Name)


# ---------------------------------------------------------------- project scripts
# Names do not survive a call, so a project's check script was read again in every call that
# needed it (845 of 11 873 calls, 130 characters each, NameErrors when it was left out).
# use() registers a script for the folder of the active document; its names then join the
# namespace of every call made with a document of that folder (or below) active.
_script_cache = {}      # path -> ((mtime, size), names, error); reload() empties it: the kit names are new
_script_notes = []      # load errors of the running call, appended to its result


def _script_reg():
    """{folder: [script paths]} from the preferences."""
    import json
    try:
        reg = json.loads(App.ParamGet(_PREF).GetString('Scripts', '') or '{}')
        return reg if isinstance(reg, dict) else {}
    except ValueError:
        return {}


def _script_set(folder, paths):
    import json
    reg = _script_reg()
    if paths:
        reg[folder] = paths
    else:
        reg.pop(folder, None)
    App.ParamGet(_PREF).SetString('Scripts', json.dumps(reg))


def _script_folder(d):
    return os.path.dirname(os.path.realpath(d.FileName)) if d is not None and _alive(d) and d.FileName else None


def _script_here():
    """Folder whose scripts apply now: the active document's; with no saved document active,
    the only folder that has scripts (the first call of a session comes before a document)."""
    folder = _script_folder(App.ActiveDocument)
    if folder is None:
        reg = _script_reg()
        folder = next(iter(reg)) if len(reg) == 1 else None
    return folder


def _script_paths(folder):
    """Scripts registered for a folder and the folders above it, outermost first."""
    reg = _script_reg() if folder else {}
    out = []
    while reg and folder:
        out = reg.get(folder, []) + out
        up = os.path.dirname(folder)
        folder = None if up == folder else up
    return out


def _script_load(path, base):
    """(names the script defines, error text). The script runs once per change of the file, in
    a namespace that starts as the kit's; kit names stay the kit's in run()."""
    name = os.path.basename(path)
    try:
        st = os.stat(path)
    except OSError as e:
        return {}, f'{name}: {e.strerror}'
    key = (st.st_mtime_ns, st.st_size)
    hit = _script_cache.get(path)
    if hit is None or hit[0] != key:
        g = dict(base)
        g.update(__file__=path, __name__=os.path.splitext(name)[0])
        try:
            with open(path, encoding='utf-8') as f:
                exec(compile(f.read(), path, 'exec'), g)
            names = {k: v for k, v in g.items() if not k.startswith('__') and k not in base}
            names['__kit__'] = sorted(k for k, v in base.items() if g.get(k) is not v)      # redefined: not exported
            hit = (key, names, '')
        except Exception as e:
            tb = e.__traceback__
            while tb is not None and tb.tb_next is not None:
                tb = tb.tb_next
            line = getattr(e, 'lineno', None) or (tb.tb_lineno if tb is not None else '?')
            hit = (key, {}, f'{name}:{line} {type(e).__name__}: {e}')
        _script_cache[path] = hit
    return hit[1], hit[2]


def use(*paths):
    """use('check.py') - keep a project script in the namespace of every call: registered once
    for the folder of the active document (and the folders below it), remembered across FreeCAD
    restarts, read again by itself when the file changes. The script starts with the kit's
    names (App, Part, P, check, ...); a name it shares with the kit stays the kit's in run().
    A path is absolute or relative to the document's folder; with no saved document active an
    absolute path is kept for the script's own folder, and the scripts of the only folder that
    has any stay in the namespace. use() lists what is active, use(None)
    drops this folder's scripts. A script that fails to load does not stop a call: the result
    ends with ' | script name.py:line Error'."""
    folder = _script_folder(App.ActiveDocument)
    if folder is None and paths and paths[0] is not None and os.path.isabs(str(paths[0])):
        folder = os.path.dirname(os.path.realpath(str(paths[0])))
    folder = folder or _script_here()
    if folder is None:
        raise FdmkitError('use: no saved document is active; give the absolute path of a script '
                          '(it is kept for its own folder)' + _script_idle())
    base = _ns_kit()
    if paths == (None,):
        _script_set(folder, None)
    elif paths:
        cur = _script_reg().get(folder, [])
        for x in paths:
            path = os.path.realpath(x if os.path.isabs(str(x)) else os.path.join(folder, str(x)))
            if not path.endswith('.py') or not os.path.isfile(path):
                raise FdmkitError(f'use: no script {path}')
            names, err = _script_load(path, base)
            if err:
                raise FdmkitError(f'use: {err}')
            cur += [path] if path not in cur else []
            if _batch['ns'] is not None:        # usable in the rest of this call already
                _batch['ns'].update({k: v for k, v in names.items() if k not in _batch['ns'] and k != '__kit__'})
        _script_set(folder, cur)
    out = []
    for path in _script_paths(folder):
        names, err = _script_load(path, base)
        own = os.path.splitext(os.path.basename(path))[0]      # its own functions, not what it imports
        calls = [k for k, v in names.items() if callable(v) and not k.startswith('_')
                 and getattr(v, '__module__', None) == own and not isinstance(v, type)]
        kept = names.get('__kit__')
        out.append(f'{os.path.basename(path)}: ' + (err or _short(calls, 12) or 'no functions')
                   + (f' (the kit keeps its own {", ".join(kept)})' if kept else ''))
    return 'use: ' + ('; '.join(out) if out else f'no scripts for {folder}')


def _script_idle():
    """Why registered scripts are not in this call's namespace ('' when they are, or none exist)."""
    reg = _script_reg()
    if not reg or _script_paths(_script_here()):
        return ''
    return ('; scripts kept with use() load with a document of their folder active: '
            + ', '.join(sorted(os.path.basename(f) for f in reg)))


def _ns_kit():
    ns = {k: globals()[k] for k in __all__}
    ns['App'] = App
    ns['Part'] = Part
    try:
        import FreeCADGui as Gui
        ns['Gui'] = Gui
    except ImportError:
        pass
    return ns


def _ns():
    """Namespace of run(): the fdmkit calls, App, Part and, with a GUI, Gui, plus the names of
    the project scripts kept with use() for the folder of the active document."""
    ns = _ns_kit()
    base = dict(ns)
    try:
        for path in _script_paths(_script_here()):
            names, err = _script_load(path, base)
            ns.update({k: v for k, v in names.items() if k not in ns and k != '__kit__'})
            if err:
                _script_notes.append(err)
    except Exception as e:      # a broken registry must not stop the call
        _script_notes.append(f'{type(e).__name__}: {e}')
    _batch['ns'] = ns
    return ns


def _alive(d):
    """False once the document was closed inside the call (reopen())."""
    try:
        return bool(d.Name)
    except Exception:
        return False


def run(expr):
    """Run 'a(); b(); c()' as ONE transaction: one result per call, ' ; '-joined.
    Any failure rolls the whole batch back and names the failing step.
    '?expr' is read-only: its document changes are discarded, no recompute, no autosave."""
    expr = expr.strip()
    _lock_engage()
    try:
        if expr.replace(' ', '') in ('errors()', 'errors(keep=True)'):
            return _run(expr)
        # the Report view gets messages from Qt's event loop, so an error of the previous call often
        # arrives only now: count everything new since the last call
        n = len(_report_scan())
        del _script_notes[:]
        r = _run(expr)
        n += len(_report_scan())
        r += ''.join(f' | script {x}' for x in dict.fromkeys(_script_notes))
        return r + (f' | FreeCAD report: {n} new error{"s" * (n > 1)} since the last call, errors() lists them'
                    if n else '')
    finally:
        _batch['ns'] = None
        _lock_arm()


def _run(expr):
    if 'exportPageAsPdf' in expr:
        return 'ERR exportPageAsPdf crashes FreeCAD (#33798); use TechDrawGui.exportPageAsSvg'
    try:
        ast.parse(expr[1:].strip() if expr.startswith('?') else expr)
    except SyntaxError as e:
        hint = ("; '?' marks the whole expr as read-only and goes only at its very start,"
                " never inside a batch" if re.search(r'[;\n]\s*\?', expr) else '')
        return f'ERR parse: {e.msg} at col {e.offset}{hint}'
    # FreeCAD records edits per document: book a transaction in every open one, so that a
    # rollback (and '?') also covers documents reached by App.getDocument()/setActiveDocument
    docs = list(App.listDocuments().values())
    marks = {x.Name: _marks(x) for x in docs}      # for _settle() after a rollback
    keep = _cache_keep()
    del _save_after[:]
    if expr.startswith('?'):
        for x in docs:      # a read must not change the model: whatever it wrote is aborted below
            x.openTransaction('?read')
        _batch.update(mode='read', name='?read')
        try:
            ns = _ns()
            mod = ast.parse(expr[1:].strip())
            last = mod.body.pop() if mod.body and isinstance(mod.body[-1], ast.Expr) else None
            exec(compile(mod, '<fdmkit?>', 'exec'), ns)
            r = eval(compile(ast.Expression(last.value), '<fdmkit?>', 'eval'), ns) if last else None
            return 'OK' if r is None else _line(str(r))
        except Exception as e:
            return _line(f'ERR read: {type(e).__name__}: {e}{_hint(e)}')
        finally:
            _batch.update(mode=None, name=None)
            tried = False
            for x in docs:
                if _alive(x):
                    ch = x.HasPendingTransaction
                    tried = tried or ch
                    x.abortTransaction()
                    _settle(x, marks[x.Name], ch)      # no recompute debt from what the read tried
            if tried:
                _cache_back(keep)
    d = App.ActiveDocument
    if re.fullmatch(r'\s*undo\s*\(\s*\)\s*', expr):      # undo() runs outside any transaction
        d, docs = None, []
    name = expr[:60]
    names0 = set(App.listDocuments())
    undo0 = {x.Name: list(x.UndoNames) for x in docs}
    for x in docs:
        x.openTransaction(name)
    del _freeze_log[:]

    def changed():
        return [x for x in docs if _alive(x) and (x.HasPendingTransaction or list(x.UndoNames) != undo0[x.Name])]
    out, step = [], 0
    _batch.update(mode='write', name=name)
    try:
        ns = _ns()
        for step, node in enumerate(ast.parse(expr).body, 1):
            _lazy['on'] = _lazy_call(node)
            if not _lazy['on']:
                _rc_flush()
            try:
                if isinstance(node, ast.Expr):
                    r = eval(compile(ast.Expression(node.value), '<fdmkit>', 'eval'), ns)
                    out.append('OK' if r is None else str(r))
                else:
                    exec(compile(ast.Module([node], []), '<fdmkit>', 'exec'), ns)
            finally:
                _lazy['on'] = False
            for x in docs:      # a step that committed (Std_ToggleFreeze, doc.commitTransaction()) used the booking up
                if _alive(x) and not x.HasPendingTransaction and not x.getBookedTransactionID():
                    x.openTransaction(name)
        _rc_flush()
        ch = changed()
        for x in docs:
            if _alive(x):
                x.commitTransaction()
        _dirty.update(x.Name for x in ch)
        for x in ch:
            _rolled_back.pop(x.Name, None)
        for n in dict.fromkeys(_save_after):    # save() of this batch: only now, the batch is committed
            try:
                App.getDocument(n).save()
            except Exception as e:
                out.append(f'WARN save {n} failed: {e}')
        if d and _alive(d):
            _rolled_back.pop(d.Name, None)
            try:
                _autosave(d)
            except Exception as e:     # committed; only the save failed
                out.append(f'WARN autosave failed: {e}')
        return _line(' ; '.join(out) or 'OK')
    except Exception as e:
        whole = all(_alive(x) for x in docs) and set(App.listDocuments()) == names0
        _lazy['docs'].clear()       # the rollback below recomputes
        _lazy['sketches'].clear()
        ch = changed()
        for objs, want in reversed(_freeze_log):    # before the undo below: the toggle commits too
            try:
                _set_frozen(objs, not want, log=False)
            except Exception:
                pass
        live = [x for x in docs if _alive(x)]
        for x in live:
            x.abortTransaction()
            for _ in range(_undo_added(x, undo0[x.Name])):      # steps committed inside the batch
                x.undo()
        # only after every document is reverted, sources before their dependents: the properties
        # are back, so a recompute is needed only for what _settle() leaves Touched
        for x in sorted(live, key=lambda x: len(x.getDependentDocuments())):
            if not _settle(x, marks[x.Name], x in ch):
                _rc(x)
            if x in ch or x == d:
                _rolled_back[x.Name] = True
        _cache_back(keep)
        msg = str(e) if isinstance(e, FdmkitError) else f'{type(e).__name__}: {e}{_hint(e)}'
        if whole:
            tail = ' (batch rolled back)' if step > 1 else ''
        else:   # reopen()/new()/closeDocument inside the batch: a closed or new document is not rolled back
            tail = ' (a document was opened or closed during the call: earlier steps may NOT be rolled back)'
        return _line(f'ERR step {step}: {msg}' + tail)
    finally:
        _batch.update(mode=None, name=None)
        del _save_after[:]


# Wrong guesses that fill mcp.log (a tenth of all calls failed, a third of those on a name).
# Attribute hints come from the object itself, so they follow the FreeCAD version; the texts
# below were checked on 27.1.
_NONE_VIEW = ('ActiveView', 'setActiveObject', 'getActiveObject', 'viewAxonometric', 'viewIsometric', 'fitAll',
              'saveImage', 'getCameraNode', 'getCamera', 'setCamera')
_ATTR_HINTS = {
    'getGlobalPlacement': "a Link or group has none: its Placement is relative to its container",
}
_MSG_HINTS = (
    ('This object is immutable', 'o.Shape is read-only: change a copy, Part.Shape(o.Shape)'),
    ('NULL shape', 'a Shape is null (no geometry, or the object is in error): test sh.isNull() first'),
    ('Unit mismatch', "a Quantity met a plain number: q.Value in Python, a unit in an expression ('h + 2 mm')"),
    ('Invalid cell address or property', 'sheet.get() of an empty cell or an unknown alias: '
                                         'sheet.getContents(cell) reads any cell, P() lists the aliases'),
)


def _near(name, names, cut=0.6, parts=True):
    """Up to three of names nearest to a wrong name: same letters in another case, the wrong
    name inside a longer one ('Support' in 'AttachmentSupport'), similar spelling, then a
    name inside the wrong one."""
    import difflib
    low = name.lower()
    names = [x for x in names if not x.startswith('__')]
    out = [x for x in names if x.lower() == low]
    if parts:
        out += sorted((x for x in names if low in x.lower()), key=len)
    out += difflib.get_close_matches(name, names, 3, cut)
    if parts:
        out += sorted((x for x in names if len(x) > 4 and x.lower() in low), key=len)
    return list(dict.fromkeys(x for x in out if x != name))[:3]


def _hint_text(e):
    text = str(e)
    name = getattr(e, 'name', None)
    if isinstance(e, AttributeError) and isinstance(name, str):
        if "'NoneType' object" in text:
            if name in _NONE_VIEW:
                return ("no 3D view is in front (Gui.ActiveDocument.ActiveView is None); kit features find "
                        "their Body by the sketch or feature name, sk()/plane() take 'Body.XY'")
            return ('a lookup gave None: getObject(name) of a name that is not in that document '
                    '(the Name, not the Label), or no view or selection')
        near = _near(name, dir(e.obj)) if e.obj is not None else []
        return '; '.join(x for x in (_ATTR_HINTS.get(name), near and 'did you mean ' + ', '.join(near)) if x)
    if isinstance(e, NameError) and isinstance(name, str):
        g = globals().get(name)
        if type(g).__name__ == 'module':
            return f'import {g.__name__}' + (f' as {name}' if g.__name__ != name else '') + ' in the same call'
        if name in globals():
            return f'a private fdmkit name: import fdmkit; fdmkit.{name}'
        near = _near(name, list(__all__) + ['App', 'Gui', 'Part'], 0.8, False)    # a typo, not a guess
        if near:
            return 'did you mean ' + ', '.join(near)
        return ('names do not survive a call: define, import or exec() it in the same call, or keep a script '
                'with use(path)' + _script_idle())
    return next((h for key, h in _MSG_HINTS if key in text), '')


def _hint(e):
    """'; hint: ...' for an error of a known kind, else ''."""
    try:
        h = _hint_text(e)
    except Exception:
        h = ''
    return f'; hint: {h}' if h else ''


def _undo_added(d, before):
    """Number of undo steps on top of the stack that were not there before the call (the stack
    is capped, so UndoCount alone cannot tell once it is full)."""
    now = list(d.UndoNames)
    return next((k for k in range(len(now) + 1) if now[k:] == before[:len(now) - k]), 0)


def _line(s):
    """One line: FreeCAD expression errors span several lines."""
    return ' '.join(x.strip() for x in s.splitlines() if x.strip())


def _boot():
    lk = getattr(App, '_fdmkit_lock', None)
    if lk is not None:      # reload(): the old module's event filter must not outlive it
        try:
            lk.release()
        except Exception:
            pass
    App._fdmkit_lock = None
    old = getattr(App, '_fdmkit_xlink_observer', None)
    if old:
        App.removeDocumentObserver(old)
    App._fdmkit_xlink_observer = _XLinkObserver()   # harmless where paths are already relative
    App.addDocumentObserver(App._fdmkit_xlink_observer)
    if old:     # reload(): the errors already in the Report view were reported before
        try:
            _report['seen'] = _report_widget().document().blockCount() - 1
        except Exception:
            pass
    v = App.Version()
    ver = f'{v[0]}.{v[1]}.{v[2]} {v[3].split()[0]}'
    p = App.ParamGet(_PREF)
    last = p.GetString('FreeCADVersion', '')
    msg = f'fdmkit {__version__} · FreeCAD {ver}'
    if last == ver:
        App.Console.PrintMessage(msg + '\n')
    else:
        p.SetString('FreeCADVersion', ver)
        App.Console.PrintWarning(f'{msg} · FreeCAD changed (was {last or "none"}): run fdmkit.selftest()\n')


def _tipvol(d):
    return _body(d).Tip.Shape.Volume


# the CNC/CAM checks and the selftest live in their own modules; they use the helpers above
from .machining import (CNC_HOLES, CNC_LATHE_MIN_GROOVE, CNC_MAX_DRILL_LD,  # noqa: E402,F401
                        CNC_MAX_MILL_LD, CNC_MAX_REACH_D, CNC_MIN_WALL,
                        cam_del, cam_job, cam_sim, cam_slot, cnc, cnc_restore, cnc_show)
from .drawing import dim_add, dim_check, dim_layout  # noqa: E402
from .tests import selftest  # noqa: E402
