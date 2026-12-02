#!/usr/bin/env python3
"""Send one fdmkit call to the running FreeCAD over XML-RPC.

  fc.py "pad('outline', 'height')"   one transaction, one line back
  fc.py --reload                     re-import fdmkit after editing it
  fc.py --selftest                   build and check a throwaway part
"""
import os
import socket
import sys
import xmlrpc.client

MOD = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # the repo, whatever FreeCAD version links it
URL = os.environ.get('FREECAD_RPC', 'http://127.0.0.1:9875')
# Run budget of one call in seconds (the addon caps it at 1800). FreeCAD cannot cancel a started
# call: past the budget only the answer is lost. Keep the client's tool timeout above it.
TIMEOUT = float(os.environ.get('FDMKIT_RPC_TIMEOUT', '120'))
PREFLIGHT = 15      # a GUI that does not start an empty task within this is blocked or busy


class _Transport(xmlrpc.client.Transport):
    def __init__(self, timeout):
        super().__init__()
        self._timeout = timeout

    def make_connection(self, host):
        c = super().make_connection(host)
        c.timeout = self._timeout
        return c


def _proxy(timeout):
    return xmlrpc.client.ServerProxy(URL, allow_none=True, transport=_Transport(timeout))


def call(arg):
    arg = {'selftest()': '--selftest', 'reload()': '--reload'}.get(arg.strip(), arg)
    head = (f'import sys, importlib\nsys.path.count({MOD!r}) or sys.path.insert(0, {MOD!r})\n'
            'import fdmkit\n')
    if arg == '--reload':
        body = ("import fdmkit.machining, fdmkit.drawing, fdmkit.tests\n"   # submodules bind the core helpers:
                "for m in ('fdmkit', 'fdmkit.machining', 'fdmkit.drawing', 'fdmkit.tests', 'fdmkit'):\n"  # core, subs, core
                "    importlib.reload(sys.modules[m])\n"
                "fdmkit = sys.modules['fdmkit']; fdmkit._boot(); print('reloaded', fdmkit.__version__)")
    elif arg == '--selftest':
        body = 'print(fdmkit.selftest())'
    else:
        body = f'print(fdmkit.run({arg!r}))'
    late = ''
    try:
        st = _status()
        if st is not None:
            late = _late_result()
            if st.get('state') in ('busy', 'stuck'):
                return (f"RPC ERR FreeCAD is still running an earlier call ({st.get('running_for_seconds', 0):.0f} s so far) "
                        'and cannot be interrupted; nothing was started, wait and call again' + late)
            why = st.get('blocked_reason') or ''
            if why and 'mouse' not in why:          # a held mouse button delays a call by 5 s at most
                return f'RPC ERR {why}: ask the user to close it; nothing was started' + late
        if st is None or st.get('heartbeat_stale', True):     # old addon, or no timer tick for 2 s: ask the GUI thread
            r0 = _proxy(PREFLIGHT + 15).execute_code('pass', PREFLIGHT)
            e0 = '' if r0.get('success') else str(r0.get('error') or r0.get('message') or '')
            if 'to start' in e0 or 'unavailable' in e0 or r0.get('code') == 'GUI_DISPATCH_STUCK':
                return 'RPC ERR ' + e0 + late   # blocked or busy GUI: answered in 15 s, nothing was started
        r = _proxy(TIMEOUT + 60).execute_code(head + body, TIMEOUT)
    except socket.timeout:
        return ('RPC ERR no answer from FreeCAD (GUI thread busy or frozen); the call may still be '
                'running, wait before the next call')
    except OSError as e:
        return f'ERR FreeCAD RPC unreachable at {URL}: {e}'
    if r.get('mutation_outcome') == 'still_running' and r.get('task_id'):
        _late.update(id=r['task_id'], expr=arg[:60])
        return (f'RPC ERR no result within {TIMEOUT:g} s: the call is STILL RUNNING in FreeCAD and cannot be '
                'cancelled. Do not repeat it; the next call brings its result once it has finished' + late)
    return _out(r) + late


_late = {}      # id and text of the call whose answer the timeout lost while FreeCAD went on with it


def _out(r):
    msg = r.get('message') or r.get('error') or str(r)
    return msg.split('Output: ', 1)[-1].strip() if r.get('success') else 'RPC ERR ' + msg


def _status():
    """GUI dispatch state from the addon's own thread (answers while the GUI thread is busy);
    None from an addon without get_rpc_status."""
    try:
        return _proxy(10).get_rpc_status()['gui_dispatch']
    except (xmlrpc.client.Fault, KeyError, TypeError):
        return None


def _late_result():
    """' | late result ...' once the call that timed out has finished, else ''."""
    if not _late:
        return ''
    try:
        t = _proxy(10).get_task_status(_late['id'])
    except xmlrpc.client.Fault:
        t = {}
    task = t.get('task') or {}
    if task.get('state') in ('done', 'failed'):
        res = task.get('result')
        text = _out(res) if isinstance(res, dict) else f'RPC ERR {res}'
        out = f" | late result of the timed-out call '{_late['expr']}': {text}"
    elif task:
        return ''                   # still running
    else:
        out = f" | the result of the timed-out call '{_late['expr']}' is gone (FreeCAD restarted?)"
    _late.clear()
    return out


if __name__ == '__main__':
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    print(call(sys.argv[1]))
