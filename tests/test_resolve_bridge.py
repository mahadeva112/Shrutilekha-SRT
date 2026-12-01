import base64
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from types import SimpleNamespace
from resolve_bridge import BridgeClient, BridgeError, RemoteObject, lua_value, mailbox_lock
import audio_to_srt as workflow

class BridgeTests(unittest.TestCase):
    def test_frozen_bridge_uses_the_running_build_for_its_loader(self):
        with tempfile.TemporaryDirectory() as tmp:
            staged_exe = str(Path(tmp) / "Srutilekha.exe")
            with patch.object(workflow.sys, "frozen", True, create=True), \
                 patch.object(workflow.sys, "executable", staged_exe):
                self.assertEqual(workflow.get_project_dir(), tmp)

    def test_apply_api_failure_reports_to_window_and_restores_workflow(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_client=SimpleNamespace(connect=lambda:({},object()),rejected_style_properties=0)
            def failing_main():
                run=workflow.Run()
                run.launch_loader()
                raise BridgeError('AppendToTimeline unavailable')
            with patch('resolve_bridge.BridgeClient',return_value=fake_client), \
                 patch.object(workflow,'LOGS_DIR',tmp),patch.object(workflow,'log'), \
                 patch.object(workflow,'main',side_effect=failing_main), \
                 patch.object(workflow.Run,'launch_loader',return_value=True) as launch, \
                 patch.object(workflow.Run,'report') as report,patch.object(workflow.Run,'cleanup') as cleanup:
                from resolve_bridge import _run_workflow
                _run_workflow()
                self.assertTrue(report.call_args.args[1].startswith('ERROR\n'))
                self.assertIn('AppendToTimeline unavailable',report.call_args.args[1])
                cleanup.assert_called_once()
                self.assertIs(workflow.Run.launch_loader,launch)

    def test_resolve_21_flagged_collections_map_real_clips(self):
        with tempfile.TemporaryDirectory() as tmp:
            client=BridgeClient(tmp,Path(tmp)/'prefs')
            media=SimpleNamespace(GetClipProperty=lambda:{'File Path':'demo.wav'})
            clip=SimpleNamespace(GetMediaPoolItem=lambda:media,GetLeftOffset=lambda:0,
                                 GetStart=lambda:24,GetEnd=lambda:48,GetPlayBackSpeed=lambda:1)
            with patch.object(client,'request',return_value={'1':clip,'__flags':0}):
                clips=client.call(1,'GetItemListInTrack',['audio',2])
            count,path=workflow.collect_clip_ranges(SimpleNamespace(ranges=str(Path(tmp)/'ranges')),
                                                    None,clips,24,0)
            self.assertEqual((count,path),(1,'demo.wav'))
            with patch.object(client,'request',return_value={'__flags':0}):
                self.assertEqual(client.call(1,'GetClipList',[]),[])
            with patch.object(client,'request',return_value={'File Path':'demo.wav','__flags':0}):
                self.assertEqual(client.call(1,'GetClipProperty',[])['File Path'],'demo.wav')

    def test_media_api_failure_is_reported_instead_of_silently_skipping_audio(self):
        clip=SimpleNamespace(GetMediaPoolItem=lambda:(_ for _ in ()).throw(BridgeError('API unavailable')))
        with patch.object(workflow,'log'):
            with self.assertRaisesRegex(RuntimeError,'API unavailable'):
                workflow.collect_clip_ranges(None,None,[clip],24,0)

    def test_strings_are_only_byte_escapes(self):
        text='বাংলা "\\\nreturn os.execute("bad")'
        encoded=lua_value(text)
        self.assertEqual(encoded, '"'+''.join('\\%03d'%b for b in text.encode())+'"')
        with self.assertRaises(ValueError): lua_value(float('nan'))
        self.assertEqual(lua_value([None,True,2]),'{nil,true,2}')

    def test_protocol_roundtrip_errors_and_timeout_cleanup(self):
        # Tk variables left by earlier UI tests must not be collected on the
        # responder thread: Tk then blocks that thread for about a second
        # ("main thread is not in main loop") and the 0.5 s timeout expires.
        import gc; gc.collect()
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp); prefs=folder/'Fusion.prefs'
            client=BridgeClient(folder,prefs,.5)
            def respond(ok):
                deadline=time.monotonic()+1
                while not (folder/'request.lua').exists() and time.monotonic()<deadline: time.sleep(.005)
                payload={'ok':ok,'value':{'nested':[{'__ref':4}]},'error':'restarted'}
                prefs.write_text('SrutilekhaBridgeResponse = "fixed:'+base64.b64encode(json.dumps(payload).encode()).decode()+'"')
            for ok in (True,False):
                prefs.unlink(missing_ok=True)
                thread=threading.Thread(target=respond,args=(ok,));thread.start()
                with patch('resolve_bridge.uuid.uuid4',return_value=SimpleNamespace(hex='fixed')):
                    if ok:
                        result=client.request({'op':'hello'})
                        self.assertIsInstance(result['nested'][0],RemoteObject)
                        self.assertEqual(result['nested'][0].ref,4)
                    else:
                        with self.assertRaisesRegex(BridgeError,'restarted'):client.request({'op':'hello'})
                thread.join();self.assertFalse((folder/'request.lua').exists())
            prefs.unlink();client.timeout=.05
            with self.assertRaises(BridgeError):client.request({'op':'hello'})
            self.assertFalse((folder/'request.lua').exists())

    def test_two_process_clients_cannot_overlap_mailbox(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'lock'
            with mailbox_lock(path):
                with self.assertRaises(BridgeError):
                    with mailbox_lock(path):pass
            with mailbox_lock(path):pass

    def test_style_batch_reports_rejected_properties(self):
        with tempfile.TemporaryDirectory() as tmp:
            client=BridgeClient(tmp,Path(tmp)/'prefs')
            client.pending=[]
            with patch.object(client,'request',return_value=[True,False]) as request:
                client.call(1,'SetProperty',['fontFace','Arial'])
                client.call(1,'SetProperty',['fontSize',24])
                client.flush()
            self.assertEqual(client.rejected_style_properties,1)
            self.assertEqual(len(request.call_args.args[0]['calls']),2)

    def test_clip_range_mapping_keeps_speed_and_source(self):
        clip=SimpleNamespace(GetMediaPoolItem=lambda:SimpleNamespace(GetClipProperty=lambda:{'File Path':'demo.wav'}),GetLeftOffset=lambda:24,GetStart=lambda:48,GetEnd=lambda:96,GetPlayBackSpeed=lambda:2)
        with tempfile.TemporaryDirectory() as tmp:
            run=SimpleNamespace(ranges=str(Path(tmp)/'ranges'))
            count,path=workflow.collect_clip_ranges(run,None,[clip],24,0)
            self.assertEqual((count,path),(1,'demo.wav'))
            self.assertEqual(Path(run.ranges).read_text().strip(),'v2 24 120 48 24 0 2 demo.wav')

    def test_import_styles_only_new_cues_when_resolve_uses_old_track(self):
        old=SimpleNamespace(GetStart=lambda:0);new=SimpleNamespace(GetStart=lambda:24)
        tracks={1:[old]}
        def add(kind):tracks[2]=[];return True
        def append(items):
            self.assertEqual(set(items[0]),{'mediaPoolItem'})
            tracks[1].append(new);return True
        timeline=SimpleNamespace(GetTrackCount=lambda kind:len(tracks),GetItemListInTrack=lambda kind,i:tracks[i],AddTrack=add,DeleteTrack=lambda kind,i:tracks.pop(i),SetCurrentTimecode=lambda tc:True)
        pool=SimpleNamespace(ImportMedia=lambda paths:[object()],AppendToTimeline=append)
        with patch.object(workflow,'log'):
            ok,index,items,created,error=workflow.import_srt_to_new_track(timeline,pool,'demo.srt','00:00:00:00')
        self.assertTrue(ok);self.assertEqual(items,[new]);self.assertFalse(created)
        self.assertEqual(tracks,{1:[old,new]})

    def _resolve_212_timeline(self, honour_track_index, honour_locks):
        """Appends the way Resolve 21.2 did on 2026-11-14: a plain append goes to
        the first unlocked subtitle track, after the cues already on it."""
        old=SimpleNamespace(GetStart=lambda:100)
        tracks={1:[old]};locks={}
        def add(kind):tracks[len(tracks)+1]=[];return True
        def append(infos):
            info=infos[0];start=info.get('recordFrame',0) if honour_track_index else None
            if 'trackIndex' in info and not honour_track_index:
                return False                                    # refused, nothing placed
            if honour_track_index and 'trackIndex' in info:
                target=info['trackIndex']
            else:
                free=[i for i in sorted(tracks) if not (honour_locks and locks.get(i))]
                if not free:return False
                target=free[0]
            begin=start if start is not None else (tracks[target][-1].GetStart()+50 if tracks[target] else 0)
            tracks[target].append(SimpleNamespace(GetStart=lambda b=begin:b,GetName=lambda:'cue'))
            return [object()]
        timeline=SimpleNamespace(GetTrackCount=lambda kind:len(tracks),GetItemListInTrack=lambda kind,i:list(tracks[i]),
                                 AddTrack=add,DeleteTrack=lambda kind,i:tracks.pop(i),SetCurrentTimecode=lambda tc:True,
                                 GetIsTrackLocked=lambda kind,i:locks.get(i,False),
                                 SetTrackLock=lambda kind,i,v:locks.__setitem__(i,v) or True)
        pool=SimpleNamespace(ImportMedia=lambda paths:[object()],AppendToTimeline=append)
        return timeline,pool,tracks,locks

    def test_import_names_the_new_track_and_timeline_start(self):
        timeline,pool,tracks,locks=self._resolve_212_timeline(True,True)
        with patch.object(workflow,'log'):
            ok,index,items,created,error=workflow.import_srt_to_new_track(timeline,pool,'demo.srt','01:00:00:00',86400)
        self.assertTrue(ok);self.assertEqual((index,created),(2,True))
        self.assertEqual([i.GetStart() for i in items],[86400])
        self.assertEqual(len(tracks[1]),1)

    def test_playhead_goes_back_where_the_user_left_it(self):
        """Placing sets the playhead to the timeline start and AppendToTimeline
        leaves it past the appended clip; the user's position comes back."""
        for appended in (True, False):
            with self.subTest(appended=appended):
                state={'tc':'01:00:10:00'};tracks={1:[]}
                def append(items):
                    state['tc']='01:59:00:00'
                    if appended:tracks[len(tracks)].append(SimpleNamespace(GetStart=lambda:86400,GetName=lambda:'cue'))
                    return True
                def add(kind):tracks[len(tracks)+1]=[];return True
                def set_tc(tc):state['tc']=tc;return True
                timeline=SimpleNamespace(GetTrackCount=lambda kind:len(tracks),GetItemListInTrack=lambda kind,i:tracks[i],
                                         AddTrack=add,DeleteTrack=lambda kind,i:tracks.pop(i),
                                         GetCurrentTimecode=lambda:state['tc'],SetCurrentTimecode=set_tc)
                pool=SimpleNamespace(ImportMedia=lambda paths:[object()],AppendToTimeline=append)
                with patch.object(workflow,'log'):
                    ok=workflow.import_srt_to_new_track(timeline,pool,'demo.srt','01:00:00:00',86400)[0]
                self.assertEqual(ok,appended)
                self.assertEqual(state['tc'],'01:00:10:00')

    def test_import_locks_old_tracks_when_resolve_refuses_track_index(self):
        timeline,pool,tracks,locks=self._resolve_212_timeline(False,True)
        with patch.object(workflow,'log') as log:
            ok,index,items,created,error=workflow.import_srt_to_new_track(timeline,pool,'demo.srt','01:00:00:00',86400)
        self.assertTrue(ok);self.assertEqual((index,created),(2,True))
        self.assertEqual(len(tracks[1]),1)                      # the old cue stays alone
        self.assertEqual(locks,{1:False})                       # and its track is unlocked again
        self.assertTrue(any('locked' in str(c) for c in log.call_args_list))

    def test_cues_appended_after_old_ones_are_moved_to_the_new_track(self):
        """Resolve 21.2 on 2026-11-14: trackIndex ignored, the SRT appended to
        track 1 after the 45 cues already there, 1431 frames late."""
        class Cue:
            def __init__(self,start,text='cue'):self.start,self.text=start,text
            def GetStart(self):return self.start
            def GetName(self):return self.text
        tracks={1:[Cue(86406),Cue(87802)]}
        def append(infos):
            end=tracks[1][-1].GetStart()+30
            tracks[1].extend([Cue(end),Cue(end+40)]);return [object()]
        def move(items,position,linked):
            shift=position['startFrame']-min(i.start for i in items)
            for track in tracks.values():
                track[:]=[i for i in track if i not in items]
            for i in items:i.start+=shift
            tracks[position['trackIndex']].extend(items);return True
        timeline=SimpleNamespace(GetTrackCount=lambda kind:len(tracks),GetItemListInTrack=lambda kind,i:list(tracks[i]),
                                 AddTrack=lambda kind:tracks.__setitem__(len(tracks)+1,[]) or True,
                                 DeleteTrack=lambda kind,i:tracks.pop(i),SetCurrentTimecode=lambda tc:True,
                                 GetIsTrackLocked=lambda kind,i:False,SetTrackLock=lambda kind,i,v:True,MoveItems=move)
        pool=SimpleNamespace(ImportMedia=lambda paths:[object()],AppendToTimeline=append)
        with patch.object(workflow,'log'):
            ok,index,items,created,error=workflow.import_srt_to_new_track(
                timeline,pool,'demo.srt','01:00:00:00',86400,86406)
        self.assertTrue(ok);self.assertEqual((index,created),(2,True))
        self.assertEqual([i.GetStart() for i in items],[86406,86446])
        self.assertEqual([i.GetStart() for i in tracks[1]],[86406,87802])   # the user's cues, untouched

    def _old_resolve_timeline(self, can_delete=True):
        """An older Resolve as reported on 2026-11-15: a clipInfo append puts the
        SRT at the END of the video, and there is no MoveItems. A plain append
        goes to the first unlocked subtitle track: at the SRT's own times when
        that track is empty, after its cues otherwise."""
        class Cue:
            def __init__(self,start,text='cue'):self.start,self.text=start,text
            def GetStart(self):return self.start
            def GetName(self):return self.text
        video_end=95000
        tracks={1:[Cue(86406),Cue(87802)]};locks={};enabled={}
        def append(infos):
            info=infos[0]
            if 'trackIndex' in info:
                tracks[info['trackIndex']].extend([Cue(video_end),Cue(video_end+40)]);return [object()]
            target=next(i for i in sorted(tracks) if not locks.get(i))
            begin=tracks[target][-1].start+30 if tracks[target] else 86406
            tracks[target].extend([Cue(begin),Cue(begin+40)]);return [object()]
        def delete(items,ripple):
            for track in tracks.values():
                track[:]=[i for i in track if i not in items]
            return True
        timeline=SimpleNamespace(GetTrackCount=lambda kind:len(tracks),GetItemListInTrack=lambda kind,i:list(tracks[i]),
                                 AddTrack=lambda kind:tracks.__setitem__(len(tracks)+1,[]) or True,
                                 DeleteTrack=lambda kind,i:tracks.pop(i),SetCurrentTimecode=lambda tc:True,
                                 GetTrackLock=lambda kind,i:locks.get(i,False),
                                 SetTrackLock=lambda kind,i,v:locks.__setitem__(i,v) or True,
                                 GetTrackEnable=lambda kind,i:enabled.get(i,True),
                                 SetTrackEnable=lambda kind,i,v:enabled.__setitem__(i,v) or True,
                                 GetName=lambda:'Main')
        if can_delete:timeline.DeleteClips=delete
        pool=SimpleNamespace(ImportMedia=lambda paths:[object()],AppendToTimeline=append)
        return timeline,pool,tracks,locks,enabled

    def test_cues_put_at_the_video_end_are_taken_back_and_placed_again(self):
        timeline,pool,tracks,locks,enabled=self._old_resolve_timeline()
        with patch.object(workflow,'log') as log:
            ok,index,items,created,error=workflow.import_srt_to_new_track(
                timeline,pool,'demo.srt','01:00:00:00',86400,86406)
        self.assertTrue(ok);self.assertEqual((index,created),(2,True))
        self.assertEqual([i.GetStart() for i in items],[86406,86446])
        self.assertEqual([i.GetStart() for i in tracks[2]],[86406,86446])   # nothing left at the end
        self.assertEqual([i.GetStart() for i in tracks[1]],[86406,87802])   # the user's cues, untouched
        self.assertEqual(locks,{1:False})
        logged=' '.join(str(c) for c in log.call_args_list)
        self.assertIn('Took the 2 new cue(s) off track 2 again',logged)
        self.assertIn('with 1 other subtitle track(s) locked',logged)

    def test_misplaced_cues_stay_when_they_cannot_be_taken_back(self):
        timeline,pool,tracks,locks,enabled=self._old_resolve_timeline(can_delete=False)
        with patch.object(workflow,'log') as log:
            ok,index,items,created,error=workflow.import_srt_to_new_track(
                timeline,pool,'demo.srt','01:00:00:00',86400,86406)
        self.assertTrue(ok);self.assertEqual(index,2)
        self.assertEqual(sum(len(t) for t in tracks.values()),4)            # placed once, never twice
        self.assertIn('Keeping the cues where Resolve put them',' '.join(str(c) for c in log.call_args_list))

    def undo_timeline(self):
        tracks = [
            SimpleNamespace(name="Existing", enabled=True, ids=["old-cue"]),
            SimpleNamespace(name="Disabled", enabled=False, ids=["hidden-cue"]),
            SimpleNamespace(name="New", enabled=True, ids=["generated-cue"]),
        ]
        def track(index):
            return tracks[index - 1]
        def set_track(index, field, value):
            setattr(track(index), field, value)
            return True
        def delete_track(_kind, index):
            tracks.pop(index - 1)
            return True
        timeline = SimpleNamespace(
            GetUniqueId=lambda: "timeline-id",
            GetTrackCount=lambda _kind: len(tracks),
            GetTrackName=lambda _kind, index: track(index).name,
            SetTrackName=lambda _kind, index, name: set_track(index, "name", name),
            GetTrackEnable=lambda _kind, index: track(index).enabled,
            SetTrackEnable=lambda _kind, index, state: set_track(index, "enabled", state),
            GetItemListInTrack=lambda _kind, index: [
                SimpleNamespace(GetUniqueId=lambda cue_id=cue_id: cue_id)
                for cue_id in track(index).ids
            ],
            DeleteTrack=delete_track,
        )
        return timeline, tracks

    def test_undo_finds_the_generated_track_and_restores_visibility_after_reordering(self):
        timeline, tracks = self.undo_timeline()
        existing, disabled, generated = tracks
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "last_gen.txt"
            run = SimpleNamespace(id="run", last_gen=path)
            self.assertTrue(workflow.place_and_record(run, timeline, 3, True))
            self.assertFalse(existing.enabled)
            tracks[:] = [generated, disabled, existing]
            pm = SimpleNamespace(SaveProject=lambda: True)
            self.assertIn("Removed the last generated caption track", workflow.undo_subtitle_track(run, pm, timeline))
            self.assertEqual(tracks, [disabled, existing])
            self.assertTrue(existing.enabled)
            self.assertFalse(disabled.enabled)
            self.assertFalse(path.exists())

    def test_undo_preserves_tracks_and_record_when_ownership_or_deletion_fails(self):
        for failure in ("legacy", "different timeline", "moved cues", "extra cues", "refused"):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as tmp:
                timeline, tracks = self.undo_timeline()
                path = Path(tmp) / "last_gen.txt"
                run = SimpleNamespace(id="run", last_gen=path)
                self.assertTrue(workflow.place_and_record(run, timeline, 3, True))
                expected = len(tracks)
                if failure == "legacy":
                    path.write_text("subtitle 3 Main")
                elif failure == "different timeline":
                    timeline.GetUniqueId = lambda: "different-id"
                elif failure == "moved cues":
                    tracks[1].ids = tracks[2].ids
                    tracks[2].ids = []
                elif failure == "extra cues":
                    tracks[2].ids.append("user-cue")
                else:
                    timeline.DeleteTrack = lambda *_args: False
                pm = SimpleNamespace(SaveProject=lambda: self.fail("Undo saved after failure"))
                self.assertTrue(workflow.undo_subtitle_track(run, pm, timeline).startswith("ERROR\n"))
                self.assertEqual(len(tracks), expected)
                self.assertTrue(path.exists())

    def test_cues_sharing_an_old_track_turn_nothing_off(self):
        timeline,pool,tracks,locks,enabled=self._old_resolve_timeline()
        with tempfile.TemporaryDirectory() as tmp:
            run=SimpleNamespace(last_gen=str(Path(tmp)/'last_gen.txt'))
            workflow.place_and_record(run,timeline,1,False)
            self.assertEqual(enabled,{})
            self.assertFalse(Path(run.last_gen).exists())

    def test_first_cue_time_skips_the_blank_anchor(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'a.srt'
            path.write_text('1\n00:00:00,000 --> 00:00:00,040\n \n\n2\n00:00:01,250 --> 00:00:02,000\nনমস্কার\n',encoding='utf-8')
            self.assertEqual(workflow.srt_first_cue_seconds(str(path)),1.25)
            self.assertEqual(workflow.first_cue_frame(str(path),24,86400),86430)

    def test_bridge_prefetches_item_info_and_forgets_it_after_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            client=BridgeClient(tmp,Path(tmp)/'prefs')
            sent=[]
            def request(payload):
                sent.append(payload.get('op') if payload.get('op')!='call' else payload['method'])
                if payload.get('op')=='caption_info':return [{'name':'a','start':10,'end':20,'id':'cue-a'},{'name':'b','start':30,'end':40,'id':'cue-b'}]
                if payload.get('method')=='GetItemListInTrack':return [{'__ref':5},{'__ref':6}]
                return True
            with patch.object(client,'request',side_effect=lambda p:client._decode(request(p))):
                items=client.call(1,'GetItemListInTrack',['subtitle',1])
                self.assertEqual([i.GetStart() for i in items]+[items[1].GetEnd()],[10,30,40])
                self.assertEqual([i.GetUniqueId() for i in items], ['cue-a', 'cue-b'])
                self.assertEqual(sent,['GetItemListInTrack','caption_info'])   # one round trip for all
                client.call(1,'MoveItems',[items,{'trackIndex':2}])
                items[0].GetStart()
                self.assertEqual(sent[-1],'GetStart')                        # cache dropped after a change

    def test_refused_style_batch_stops_further_writes(self):
        with tempfile.TemporaryDirectory() as tmp:
            client=BridgeClient(tmp,Path(tmp)/'prefs')
            client.pending=[]
            with patch.object(client,'request',return_value=[False]*100) as request:
                for n in range(300):
                    client.call(1,'SetProperty',['fontFace','x'])
                client.flush()
            self.assertEqual(request.call_count,1)            # 2 of 3 batches never sent
            self.assertEqual(client.rejected_style_properties,300)

if __name__=='__main__': unittest.main()
