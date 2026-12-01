"""Local request mailbox for Resolve's restricted Lua host; no Python API import."""
import base64
import json
import math
import os
from pathlib import Path
import re
import threading
import time
import uuid
from contextlib import contextmanager
from app_runtime import user_dir


class BridgeError(RuntimeError):
    pass


STRING_PIECE = 200


def request_source(payload):
    """Lua source for a request, one table element per line."""
    return 'return ' + lua_value(payload).replace(',', ',\n') + '\n'


def read_response_file(path):
    """Base64 body written by the bridge with FileIO, or None until it ends with END."""
    try:
        lines = path.read_text(encoding='ascii', errors='replace').splitlines()
    except OSError:
        return None
    lines = [line.strip() for line in lines if line.strip()]
    if not lines or lines[-1] != 'END':
        return None
    return ''.join(lines[:-1])


def remove_quietly(path, attempts=5):
    for _ in range(attempts):
        try:
            path.unlink(missing_ok=True)
            return True
        except OSError:
            time.sleep(.02)  # Resolve may still be closing the file.
    return False


LIST_RESULTS = frozenset({'GetItemListInTrack', 'GetClipList', 'GetSubFolderList',
                          'ImportMedia', 'AppendToTimeline', 'GetProjectListInCurrentFolder'})


def normalize_list_result(value):
    """Resolve 21.1 Lua collections carry __flags alongside 1-based items."""
    if not isinstance(value, dict):
        return value
    entries = [(str(k), v) for k, v in value.items() if k != '__flags']
    if not entries:
        return []
    if all(k.isdigit() and int(k) >= 1 for k, _ in entries):
        return [v for k, v in sorted(entries, key=lambda pair: int(pair[0]))]
    raise BridgeError('Resolve returned an unexpected clip collection; reconnect the app.')


@contextmanager
def mailbox_lock(path, timeout=0):
    """Windows process lock; automatically released if the app exits."""
    import msvcrt
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a+b') as handle:
        if not path.stat().st_size:
            handle.write(b'0'); handle.flush()
        deadline = time.monotonic() + timeout
        while True:
            try:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise BridgeError('Another Srutilekha operation is running. Close its caption window before connecting again.')
                time.sleep(.04)
        try:
            yield
        finally:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


def write_launcher(target, directory=None):
    from app_runtime import resources
    directory = Path(directory) if directory else user_dir() / 'resolve-bridge'
    directory = directory.resolve()
    directory.mkdir(parents=True, exist_ok=True)
    source = (resources() / 'resolve_bridge.lua').read_text(encoding='utf-8')
    Path(target).write_text(source.replace('"__SRUTILEKHA_MAILBOX__"', lua_value(str(directory))), encoding='utf-8')


def lua_value(value):
    """Encode only data, with unambiguous UTF-8 byte escapes in Lua strings."""
    if isinstance(value, RemoteObject):
        return '{["__ref"]=' + str(value.ref) + '}'
    if value is None:
        return 'nil'
    if isinstance(value, bool):
        return 'true' if value else 'false'
    if isinstance(value, (int, float)):
        if not math.isfinite(value):
            raise ValueError('Non-finite bridge number')
        return repr(value)
    if isinstance(value, str):
        # Byte escapes never contain ',' or a newline, so a long string is split
        # into concatenated pieces; this keeps every request line short for
        # Resolve 21.2's FileIO ReadLine.
        data = value.encode('utf-8')
        pieces = ['"' + ''.join('\\%03d' % b for b in data[i:i+STRING_PIECE]) + '"'
                  for i in range(0, len(data), STRING_PIECE)] or ['""']
        return '..\n'.join(pieces)
    if isinstance(value, (list, tuple)):
        return '{' + ','.join(lua_value(v) for v in value) + '}'
    if isinstance(value, dict):
        return '{' + ','.join('['+lua_value(k)+']='+lua_value(v) for k,v in value.items()) + '}'
    raise TypeError('Unsupported bridge value: '+type(value).__name__)


class RemoteObject:
    def __init__(self, client, ref):
        self.client, self.ref = client, ref

    def __getattr__(self, method):
        if method.startswith('_'):
            raise AttributeError(method)
        return lambda *args: self.client.call(self.ref, method, list(args))


class BridgeClient:
    def __init__(self, directory=None, prefs=None, timeout=20):
        self.directory = Path(directory) if directory else user_dir() / 'resolve-bridge'
        self.directory.mkdir(parents=True, exist_ok=True)
        self.prefs = Path(prefs) if prefs else Path(os.environ['APPDATA']) / (
            'Blackmagic Design/DaVinci Resolve/Support/Fusion/Profiles/Default/Fusion.prefs')
        self.timeout = timeout
        self.lock = threading.Lock()
        self.session = None
        self.pending = None
        self.cache = {}
        self.rejected_style_properties = 0
        self.styles_refused = False

    def _decode(self, value):
        if isinstance(value, dict):
            if set(value) == {'__ref'}:
                return RemoteObject(self, value['__ref'])
            return {k:self._decode(v) for k,v in value.items()}
        if isinstance(value, list):
            return [self._decode(v) for v in value]
        return value

    def request(self, payload):
        with self.lock, mailbox_lock(self.directory / 'request.lock', self.timeout):
            request_id = uuid.uuid4().hex
            payload = dict(payload, id=request_id, protocol=1)
            if self.session:
                payload['session'] = self.session
            request_path = self.directory / 'request.lua'
            response_path = self.directory / ('response-'+request_id+'.txt')
            scratch = self.directory / ('request-'+request_id+'.tmp')
            scratch.write_text(request_source(payload), encoding='utf-8')
            deadline = time.monotonic()+self.timeout
            while True:
                try:
                    os.replace(scratch, request_path)
                    break
                except PermissionError:
                    # Resolve 21.2 reads the request with FileIO and may hold it open briefly.
                    if time.monotonic() >= deadline:
                        scratch.unlink(missing_ok=True)
                        raise BridgeError('Resolve is holding the bridge request file. Try Connect again.')
                    time.sleep(.02)
            try:
                prefs_checked = 0.0
                while time.monotonic() < deadline:
                    body = read_response_file(response_path)
                    # The prefs file is only a fallback and can be hundreds of
                    # KB; read it a few times a second, not on every poll.
                    if body is None and time.monotonic() - prefs_checked >= .1:
                        prefs_checked = time.monotonic()
                        try:
                            content = self.prefs.read_text(encoding='utf-8', errors='replace')
                        except OSError:
                            content = ''
                        match = re.search(r'SrutilekhaBridgeResponse\s*=\s*"'+request_id+r':([A-Za-z0-9+/=]+)"',content)
                        body = match.group(1) if match else None
                    if body is not None:
                        response = json.loads(base64.b64decode(body, validate=True))
                        if not response.get('ok'):
                            raise BridgeError(response.get('error','Resolve bridge request failed'))
                        return self._decode(response.get('value'))
                    time.sleep(.004)
                raise BridgeError('Resolve bridge is not responding. In Resolve, open Workspace > Scripts > Srutilekha, then try Connect again.')
            finally:
                remove_quietly(response_path)
                # Do not leave a timed-out mutation to run after the user retries.
                try:
                    content = request_path.read_text(encoding='utf-8')
                    if request_id in content or lua_value(request_id) in content:
                        remove_quietly(request_path)
                except OSError:
                    pass

    def connect(self):
        self.session = None
        for stale in self.directory.glob('response-*.txt'):
            remove_quietly(stale, attempts=1)
        info = self.request({'op':'hello'})
        self.session = info['session']
        return info, RemoteObject(self, info['resolve'])

    def call(self, ref, method, args):
        if self.pending is not None and method == 'SetProperty':
            if self.styles_refused:
                self.rejected_style_properties += 1
                return False
            self.pending.append({'ref':ref,'method':method,'args':args,'argc':len(args)})
            if len(self.pending) >= 100:
                self.flush()
            return True
        if self.pending:
            self.flush()
        if not args and (ref, method) in self.cache:
            return self.cache[ref, method]
        if not method.startswith('Get'):
            # Anything that is not a getter may change the timeline.
            self.cache.clear()
        result = self.request({'op':'call','ref':ref,'method':method,'args':args,'argc':len(args)})
        if method in LIST_RESULTS:
            result = normalize_list_result(result)
        if method == 'GetItemListInTrack' and result:
            self.prefetch(result)
        return result

    def prefetch(self, items):
        """Name, start, end and ID of every item in one round trip instead of one
        call each: an import reads them for every cue, several times over."""
        refs = [item.ref for item in items if isinstance(item, RemoteObject)]
        if not refs:
            return
        try:
            values = self.request({'op':'caption_info','refs':refs})
        except BridgeError:
            return
        for ref, value in zip(refs, values if isinstance(values, list) else []):
            if isinstance(value, dict):
                for key, method in (('name','GetName'), ('start','GetStart'), ('end','GetEnd'),
                                    ('id','GetUniqueId')):
                    if key in value:
                        self.cache[ref, method] = value[key]

    def flush(self):
        if self.pending:
            calls, self.pending = self.pending, []
            if self.styles_refused:
                self.rejected_style_properties += len(calls)
                return
            results = self.request({'op':'batch','calls':calls})
            rejected = sum(value is False for value in results)
            self.rejected_style_properties += rejected
            # Resolve 21.2 refuses every subtitle style key. Once a whole batch
            # comes back refused, stop sending the rest of them.
            if len(results) >= 10 and rejected == len(results):
                self.styles_refused = True

    def style_items(self, function, items, *args, **kwargs):
        values = self.request({'op':'caption_info','refs':[item.ref for item in items]})
        for item, value in zip(items, values):
            self.cache[item.ref, 'GetName'] = value.get('name','')
            self.cache[item.ref, 'GetStart'] = value.get('start',0)
        self.pending = []
        try:
            result = function(items, *args, **kwargs)
            self.flush()
            if self.rejected_style_properties:
                import audio_to_srt
                audio_to_srt.log('Resolve did not accept %d style property writes; caption text and timings are retained.' % self.rejected_style_properties)
            return result
        finally:
            self.pending = None
            self.cache.clear()


def probe_connection():
    """Read-only handshake, avoiding the mailbox while captions are active."""
    directory = user_dir() / 'resolve-bridge'
    with mailbox_lock(directory / 'workflow.lock'):
        info, _ = BridgeClient(timeout=1).connect()
    return info


def run_workflow():
    directory = user_dir() / 'resolve-bridge'
    with mailbox_lock(directory / 'workflow.lock'):
        _run_workflow()


def _run_workflow():
    """Use the existing orchestration and form through Lua object proxies."""
    client = BridgeClient()
    info, resolve = client.connect()
    import audio_to_srt
    audio_to_srt.resolve = resolve
    original_style = audio_to_srt.apply_styles
    audio_to_srt.apply_styles = lambda items,*a,**kw: client.style_items(original_style,items,*a,**kw)
    original_report = audio_to_srt.Run.report
    def report(run, text):
        if client.rejected_style_properties:
            # Resolve 21.2 refuses every subtitle style write on every run, so
            # say what to do rather than sound like something went wrong.
            # Speaker colours travel in the SRT and are not among these writes.
            text += ('\n\nResolve does not let scripts set caption font, size, outline, shadow '
                     'or position. Set them in Inspector > Track > Track Style. '
                     'Text, timing and any speaker colours were imported.')
        return original_report(run, text)
    audio_to_srt.Run.report = report
    original_launch = audio_to_srt.Run.launch_loader
    active = []
    def launch(run):
        ok = original_launch(run)
        if ok:
            active.append(run)
        return ok
    audio_to_srt.Run.launch_loader = launch
    try:
        audio_to_srt.main()
    except Exception as exc:
        audio_to_srt.log('Resolve workflow failed: %s' % exc)
        if not active:
            raise
        run = active[-1]
        run.report('ERROR\nResolve could not finish the caption workflow.\n\n%s\n\n'
                   'Check the timeline before retrying; some captions may already have been applied.' % exc)
        run.cleanup()
    finally:
        audio_to_srt.apply_styles = original_style
        audio_to_srt.Run.report = original_report
        audio_to_srt.Run.launch_loader = original_launch
