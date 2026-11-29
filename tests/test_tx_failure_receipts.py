"""Diagnostic-only TX receipts at the real JS and Python policy boundaries.

Node supplies synthetic WebRTC objects, not real media or a Teams service.
"""
import json
import shutil
import subprocess
import unittest

from teams_transcription import b_browser_tx as tx
from teams_transcription.b_dual_policy import DUAL_CHECK_JS, OwnedSenderDualPolicy
from teams_transcription.diagnostics import response_start_failure, response_start_receipt, response_policy_failure_receipt
from teams_transcription.b_no_plc_history import NO_PLC_RECEIVER_JS


NODE = r"""
const fs=require('node:fs'),vm=require('node:vm');
const {scripts,mode}=JSON.parse(fs.readFileSync(0,'utf8'));
let guard,state,checks=0,replacements=0;
const track=()=>({kind:'audio',enabled:false,readyState:'live',id:'private-id',
  addEventListener(){},removeEventListener(){},stop(){this.readyState='ended';}});
const original=track(),output=track(),input=track();
const sender={track:original,async replaceTrack(t){this.track=t;replacements++;
  if(mode==='after_replace_track')state.control.readyState='closed';}};
const pc={connectionState:'connected',getSenders:()=>[sender],
  getTransceivers:()=>[{sender,stopped:false,currentDirection:'sendrecv',receiver:{track:input}}]};
const receiver={track:input};
const relay={connectionState:'connected',iceGatheringState:'complete',localDescription:{sdp:'synthetic'},
  getReceivers:()=>[receiver],getTransceivers:()=>[{receiver,setCodecPreferences(){}}],
  addEventListener(){},async setRemoteDescription(){this.ontrack({track:input,receiver});},
  async createAnswer(){return {};},async setLocalDescription(){},
  close(){this.connectionState='closed';}};
const capture={peers:[pc],createNativeOutputPeer:()=>relay};
const document={},location={href:'https://synthetic.invalid/private'};
const sandbox={document,location,performance:{now:()=>0},setInterval:f=>(guard=f,1),
  clearInterval(){},addEventListener(){},removeEventListener(){},console};
sandbox.window=sandbox;
sandbox.__meeting=capture;sandbox.__bMeetingId='one';
vm.createContext(sandbox);
const run=(name,args)=>vm.runInContext('('+scripts[name]+')',sandbox)(args);
(async()=>{
  await run('BIND_TX_JS',{owner:'owner',meetingId:'one',peerIndex:0,senderIndex:0});
  const binding=sandbox.__bTXBindings.get('owner');
  const decoder={receiver,inputTrack:input,track:output,ctx:{currentTime:1},valid(){
    checks++;
    if(mode==='final_verify' && checks===2)queueMicrotask(()=>state.control.readyState='closed');
    return true;
  },close(){}};
  state={control:{readyState:'open'}};
  // Real target ownership, guard and revoke closure; only decoder/WebRTC are fixtures.
  sandbox.createNoPlcReceiver=async()=>decoder;
  sandbox.RTCRtpReceiver={getCapabilities:()=>({codecs:[{mimeType:'audio/opus',clockRate:48000,channels:1}]})};
  await run('TARGET_ANSWER_JS',{owner:'owner',sdp:'synthetic'});
  state=sandbox.__bTX;checks=0;
  relay.ondatachannel({channel:{label:'native-output-owner',readyState:'open',close(){this.readyState='closed';}}});
  if(mode.startsWith('runtime_')) {
    const stimulus=mode.slice('runtime_'.length),policyId='policy';
    const args={policyId,meetingId:'one',authorize:false,initialized:true,receipt:true};
    const expected={owner:'owner',meeting_id:'one',track_id:output.id};
    decoder.stats=()=>({input:{packets:2},render:{frames:960,energy:1,duration:.02}});
    if(stimulus==='transition') {
      sandbox.__bDualPolicies=new Map([[policyId,{document,capture,href:location.href,
        meetingId:'one',binding,trackId:output.id,faulted:false,failureDetail:null}]]);
      const waiting=await run('DUAL_CHECK_JS',args);
      if(!waiting.accepted)throw Error('normal_transition_rejected');
    }
    await run('START_TX_JS',{owner:'owner'});
    const authorized=await run('DUAL_CHECK_JS',{...args,authorize:true,initialized:false,expected});
    if(!authorized.accepted || !state.muted || output.enabled)throw Error('given_not_initially_muted');
    await run('MUTE_TX_JS',{owner:'owner',muted:false});
    const samples=[0,.25,-.25,.5,-.5,0];
    const render=()=>samples.map(x=>sender.track?.enabled?x:0);
    const before=render(),events=['synthetic_share_unknown'];
    let error=false,refused=false;
    if(stimulus==='diagnostic_throw')state.txDiagnostic=new Proxy({}, {get(){throw Error('diagnostic_only');}});
    if(stimulus==='diagnostic_missing')delete state.txDiagnostic;
    if(stimulus==='diagnostic_recovery') {
      const diagnostic=state.txDiagnostic;
      delete state.txDiagnostic;state.control.onmessage();state.txDiagnostic=diagnostic;
    }
    if(stimulus==='event')state.control.onmessage();
    else if(stimulus==='guard') {decoder.valid=()=>false;guard();}
    else if(stimulus==='dual_first')sender.track=track();
    else if(stimulus==='dual_detail') {
      decoder.inputTrack=track();
      decoder.valid=()=>{state.revoke('decoder_failed');return false;};
    }
    else if(stimulus==='scope')location.href='https://synthetic.invalid/changed';
    else if(stimulus==='short_circuit') {
      sandbox.__bTX={};decoder.valid=()=>{throw Error('predicate_rechecked');};
    } else if(stimulus==='decoder_sync') {
      decoder.valid=()=>{state.revoke('decoder_failed');return false;};
    } else if(stimulus==='after') {
      decoder.stats=()=>{state.control.readyState='closed';return {};};
    } else if(stimulus!=='healthy')state.control.readyState='closed';
    const operation=stimulus==='pause'?'PAUSE_TX_JS':stimulus==='unmute'?'MUTE_TX_JS':'OBSERVE_TX_JS';
    if(stimulus==='unmute')await run('MUTE_TX_JS',{owner:'owner',muted:true});
    if(!['event','guard','dual_first','dual_detail','authorize'].includes(stimulus)) {
      try{await run(operation,{owner:'owner',muted:false});}catch{error=true;}
    }
    events.push('synthetic_operation');
    const receipt=await run('DUAL_CHECK_JS',stimulus==='authorize'?{...args,authorize:true,expected}:args);
    const after=render();
    // Fault latches: no later check/unmute may restore a rejected capability.
    if(stimulus!=='healthy') {
      try{await run('MUTE_TX_JS',{owner:'owner',muted:false});}catch{refused=true;}
    }
    const later=await run('DUAL_CHECK_JS',args);
    events.push('synthetic_cleanup');
    const cleanup=await run('STOP_TX_JS',{owner:'owner'});
    process.stdout.write(JSON.stringify({authorized:authorized.accepted,before,after,error,refused,
      receipt,later,cleanup,ended:output.readyState==='ended',restored:sender.track===original,
      remaining:!!sandbox.__bTXOwnedStates.size,replacements,events}));return;
  }
  if(mode.startsWith('replacement_')) {
    await run('START_TX_JS',{owner:'owner'});
    const policyId='policy';
    await run('DUAL_CHECK_JS',{policyId,meetingId:'one',authorize:true,initialized:false,
      expected:{owner:'owner',meeting_id:'one',track_id:output.id},receipt:true});
    const name=mode.slice('replacement_'.length);
    const replacement=name==='null'?null:name==='original'?original:track();
    if(name==='other')replacement.kind='video';
    if(name==='ended')replacement.readyState='ended';
    if(name==='enabled')replacement.enabled=true;
    sender.track=replacement;guard();
    // A later mutation must not rewrite the event-time receipt.
    if(replacement) {replacement.enabled=false;replacement.readyState='ended';}
    const receipt=await run('DUAL_CHECK_JS',{policyId,meetingId:'one',authorize:false,initialized:true,receipt:true});
    await run('STOP_TX_JS',{owner:'owner'});
    process.stdout.write(JSON.stringify({receipt,ended:output.readyState==='ended',
      foreignPreserved:sender.track===replacement}));return;
  }
  if(mode==='before_replace_track')state.control.readyState='closed';
  if(mode==='fault_state_current')sandbox.__bTX={};
  if(mode==='fault_receiver_track_match')receiver.track=track();
  if(mode==='fault_relay_connected')relay.connectionState='disconnected';
  if(mode==='fault_decoder_valid')decoder.valid=()=>false;
  if(mode==='fault_source_invalidated')state.revoke('source_invalidated');
  if(mode==='fault_short_circuit') {
    sandbox.__bTX={};decoder.valid=()=>{throw new Error('must not be re-evaluated');};
  }
  let error=null;
  try{await run('START_TX_JS',{owner:'owner'});}catch(e){error=e.message;}
  const pre={muted:state.muted,enabled:output.enabled,replacements};
  let audio;
  if(mode==='healthy_audio') {
    // Synthetic sample gate only, not a WebRTC/remote audibility claim.
    const samples=[0,.25,-.25,.5,-.5,0];
    const render=()=>samples.map(value=>sender.track?.enabled?value:0);
    const initial=render();
    await run('MUTE_TX_JS',{owner:'owner',muted:false});
    const active=render();
    await run('MUTE_TX_JS',{owner:'owner',muted:true});
    audio={initial,active,muted:render()};
  }
  await run('STOP_TX_JS',{owner:'owner'});
  process.stdout.write(JSON.stringify({error,pre,ended:output.readyState==='ended',
    restored:sender.track===original,remaining:!!sandbox.__bTX,...(audio?{audio}:{})}));
})().catch(e=>{console.error(e);process.exitCode=1;});
"""


def replay(mode):
    executable=shutil.which('node')
    if executable is None:
        raise RuntimeError('Node is required for the diagnostic acceptance fixture')
    result=subprocess.run([executable,'-e',NODE],input=json.dumps({'mode':mode,
        'scripts':{**{key:getattr(tx,key) for key in ('BIND_TX_JS','START_TX_JS','STOP_TX_JS','MUTE_TX_JS','OBSERVE_TX_JS','PAUSE_TX_JS')},
            'TARGET_ANSWER_JS':tx.TARGET_ANSWER_JS.replace(NO_PLC_RECEIVER_JS,''),
            'DUAL_CHECK_JS':DUAL_CHECK_JS}}),
        text=True,capture_output=True,timeout=10)
    if result.returncode:
        raise AssertionError(result.stderr)
    return json.loads(result.stdout)


class TXFailureReceiptTests(unittest.TestCase):
    def test_healthy_synthetic_samples_follow_existing_mute_gate(self):
        actual=replay('healthy_audio')
        self.assertEqual(actual['audio'],{'initial':[0]*6,
            'active':[0,.25,-.25,.5,-.5,0],'muted':[0]*6})
        self.assertIsNone(actual['error'])
        self.assertTrue(actual['ended'])
        self.assertTrue(actual['restored'])

    def test_three_install_checkpoints_keep_mute_restore_and_first_error(self):
        for checkpoint in ('before_replace_track','after_replace_track','final_verify'):
            with self.subTest(checkpoint=checkpoint):
                actual=replay(checkpoint)
                receipt=response_start_failure(RuntimeError('Error: '+actual['error']),
                    'native_output_attach',output_step='sender_install')
                self.assertEqual(receipt.get('checkpoint'),checkpoint)
                self.assertEqual(receipt['first_failed_condition'],'control_open')
                self.assertIsNone(receipt['first_revoke_reason'])
                self.assertIsNone(receipt['source_failure_group'])
                self.assertEqual(receipt['output_error_code'],'target_not_ready')
                self.assertEqual(actual['pre'],{'muted':True,'enabled':False,
                    'replacements':0 if checkpoint=='before_replace_track' else 1})
                self.assertTrue(actual['ended'])
                self.assertTrue(actual['restored'])
                self.assertFalse(actual['remaining'])

    def test_healthy_install_keeps_initial_mute_and_has_no_failure(self):
        actual=replay('healthy')
        self.assertIsNone(actual['error'])
        self.assertEqual(actual['pre'],{'muted':True,'enabled':False,'replacements':1})
        self.assertTrue(actual['ended'])
        self.assertTrue(actual['restored'])

    def test_first_false_condition_is_not_a_cleanup_snapshot_or_recheck(self):
        for mode,condition,reason in [('state_current','state_current',None),
                ('receiver_track_match','receiver_track_match',None),
                ('relay_connected','relay_connected',None),('decoder_valid','decoder_valid',None),
                ('source_invalidated','not_disposed','source_invalidated'),
                ('short_circuit','state_current',None)]:
            with self.subTest(mode=mode):
                actual=replay('fault_'+mode)
                receipt=response_start_failure(RuntimeError('Error: '+actual['error']),
                    'native_output_attach',output_step='sender_install')
                self.assertIn('first_failed_condition',receipt)
                self.assertEqual(receipt['first_failed_condition'],condition)
                self.assertEqual(receipt['first_revoke_reason'],reason)
                self.assertEqual(receipt['checkpoint'],'before_replace_track')
                self.assertTrue(actual['ended'])

    def test_guard_replacement_is_captured_before_revoke_and_latched(self):
        for name,kind,enabled,ready in [('null',None,None,None),
                ('original','original',False,'live'),('audio','other_audio',False,'live'),
                ('enabled','other_audio',True,'live'),('ended','other_audio',False,'ended'),
                ('other','other',False,'live')]:
            with self.subTest(replacement=name):
                actual=replay('replacement_'+name)
                receipt=actual['receipt']
                self.assertFalse(receipt['accepted'])
                self.assertEqual(receipt['reason'],'owned_identity')
                self.assertEqual(receipt['detail'],'revoked_guard_sender_track_changed')
                self.assertEqual(receipt.get('replacement_track'),kind)
                self.assertEqual(receipt.get('replacement_enabled'),enabled)
                self.assertEqual(receipt.get('replacement_ready_state'),ready)
                self.assertTrue(actual['ended'])
                self.assertTrue(actual['foreignPreserved'])


SOURCE_NODE = r"""
const {scripts,mode}=JSON.parse(require('node:fs').readFileSync(0,'utf8'));
const vm=require('node:vm');let guard;
const track=()=>({kind:'audio',enabled:true,readyState:'live',addEventListener(){},removeEventListener(){}});
const input=track(),output=track(),receiver={track:input};
const pc={remoteDescription:{},connectionState:'connected',getReceivers:()=>[receiver]};
const decoder={track:output,receiver,valid:()=>true,closing:Promise.resolve(),stats:()=>({input:{frames:0}})};
const live={pc,noPlc:decoder};
const control={readyState:'open',addEventListener(){},send(){},close(){this.readyState='closed';}};
const relay={connectionState:'connected',iceGatheringState:'complete',localDescription:{sdp:'synthetic'},
  createDataChannel:()=>control,addTrack(){},addEventListener(){},
  async setLocalDescription(){},async createOffer(){return {};},close(){this.connectionState='closed';}};
const sandbox={document:{},location:{href:'synthetic'},__live:live,RTCPeerConnection:function(){return relay;},
  MediaStream:function(){},addEventListener(){},removeEventListener(){},
  setInterval:f=>(guard=f,1),clearInterval(){}};sandbox.window=sandbox;
vm.createContext(sandbox);
const run=name=>vm.runInContext('('+scripts[name]+')',sandbox)({owner:'owner'});
(async()=>{
  await run('SOURCE_OFFER_JS');
  if(mode==='receiver_track')input.enabled=false;
  if(mode==='decoder')decoder.valid=()=>false;
  if(mode==='source_peer')pc.connectionState='failed';
  if(mode==='source_ownership')sandbox.__live={pc};
  if(mode==='source_document')sandbox.location.href='new';
  if(mode==='source_relay_control')control.readyState='closed';
  if(mode==='source_relay_control') {try{run('SOURCE_CHECK_JS');}catch{}}
  else if(mode!=='healthy')guard();
  const first=await run('SOURCE_STOP_JS');
  process.stdout.write(JSON.stringify({first,disposed:sandbox.__bNativeTXSource===undefined,
    relayClosed:relay.connectionState==='closed',controlClosed:control.readyState==='closed'}));
})().catch(e=>{console.error(e);process.exitCode=1;});
"""


class SourceFailureGroupTests(unittest.TestCase):
    def test_source_records_only_observed_first_failure_before_cleanup(self):
        for group in ('source_ownership','source_document','source_peer','receiver_track',
                'decoder','source_relay_control','healthy'):
            with self.subTest(group=group):
                result=subprocess.run(['node','-e',SOURCE_NODE],input=json.dumps({'mode':group,
                    'scripts':{key:getattr(tx,key) for key in ('SOURCE_OFFER_JS','SOURCE_CHECK_JS','SOURCE_STOP_JS')}}),
                    text=True,capture_output=True,timeout=10)
                self.assertEqual(result.returncode,0,result.stderr)
                actual=json.loads(result.stdout)
                self.assertEqual(actual.get('first'),{'source_failure_group':None if group=='healthy' else group})
                self.assertTrue(actual['disposed'])
                self.assertTrue(actual['relayClosed'])
                self.assertTrue(actual['controlClosed'])


class ReceiptBoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_missing_source_diagnostics_and_cleanup_failure_keep_existing_safety(self):
        for source_result,broken in ((None,False),({},False),(None,True)):
            with self.subTest(source_result=source_result,broken=broken):
                class Page:
                    def __init__(self):self.context=object()
                    def is_closed(self):return False
                    async def evaluate(self,script,args=None):
                        if script==tx.BIND_TX_JS:return {'owner':args['owner'],'meeting_id':'one'}
                        if script==tx.START_TX_JS:
                            raise RuntimeError('Error: Native TX disconnected or ownership/meeting binding mismatch'
                                '/tx_ready/before_replace_track/not_disposed/source_invalidated')
                        if script==tx.STOP_TX_JS:return {'cleaned':True}
                        if script==tx.SOURCE_STOP_JS:
                            if broken:raise RuntimeError('synthetic cleanup failure')
                            return source_result
                        return 'synthetic' if script in (tx.SOURCE_OFFER_JS,tx.TARGET_ANSWER_JS) else {}
                sink=tx.BrowserTXSink(Page(),meeting_id='one')
                await sink.bind();await sink.attach_live(Page())
                with self.assertRaises(RuntimeError):await sink.start()
                self.assertFalse(sink.started)
                self.assertEqual(sink.cleanup_status,'unknown' if broken else 'cleaned')
                self.assertIsNone(sink.startup_error.get('source_failure_group'))
                self.assertNotEqual(sink.last_delivery.get('drained'),True)
                if broken:
                    self.assertEqual(sink.last_delivery['reason'],'cleanup_unknown')
                    with self.assertRaisesRegex(RuntimeError,'cleanup pending'):await sink.start()

    async def test_permission_loss_mutes_before_rejecting(self):
        calls=[]
        class Frame:
            async def evaluate(self,script,args):calls.append((script,args));return {}
        sink=tx.BrowserTXSink(Frame(),meeting_id='one')
        sink.policy=lambda binding:False
        sink.binding={'owner':sink.owner,'meeting_id':'one'}
        sink.started=True
        sink._live_page=Frame()
        with self.assertRaisesRegex(RuntimeError,'authorization required'):await sink.set_muted(False)
        self.assertTrue(calls)
        self.assertEqual(calls[-1],(tx.MUTE_TX_JS,{'owner':sink.owner,'muted':True}))
        self.assertFalse(any(args.get('muted') is False for script,args in calls))

    async def test_policy_receipt_crosses_python_and_persistence_allowlists(self):
        for name in ('null','original','enabled','ended','other'):
            with self.subTest(name=name):
                wire=replay('replacement_'+name)['receipt']
                class Frame:
                    async def evaluate(self,*args):return wire
                policy=OwnedSenderDualPolicy(Frame(),'one',clock=lambda:0)
                self.assertFalse(await policy.check())
                snapshot=policy.failure_snapshot()
                self.assertEqual(snapshot['reason'],'owned_identity')
                self.assertEqual(snapshot['detail'],'revoked_guard_sender_track_changed')
                safe=response_policy_failure_receipt(snapshot)
                for key in ('replacement_track','replacement_enabled','replacement_ready_state'):
                    self.assertIn(key,safe)
                    self.assertEqual(safe[key],wire[key])
                snapshot['replacement_track']='private-content'
                self.assertNotEqual(policy.failure_snapshot()['replacement_track'],'private-content')

    async def test_policy_rejects_non_allowlisted_extra_and_malformed_values(self):
        base={'accepted':False,'reason':'owned_identity','detail':'revoked_guard_sender_track_changed',
            'replacement_track':'other_audio','replacement_enabled':True,'replacement_ready_state':'live'}
        for extra in ({'replacement_track':'https://private.invalid'}, {'replacement_enabled':1},
                {'replacement_ready_state':['live']}, {'sdp':'private-media'}, {'label':'private'},
                {'detail':'sender_track_changed'}, {'accepted':True,'reason':'none'}):
            with self.subTest(extra=extra):
                class Frame:
                    async def evaluate(self,*args):return {**base,**extra}
                policy=OwnedSenderDualPolicy(Frame(),'one',clock=lambda:0)
                self.assertFalse(await policy.check())
                self.assertEqual(policy.failure_snapshot()['reason'],'invalid_result')
                self.assertNotIn('replacement_track',policy.failure_snapshot())

    def test_policy_diagnostics_drop_unapproved_values_and_wrong_scope(self):
        unsafe={'reason':'owned_identity','detail':'revoked_guard_sender_track_changed',
            'replacement_track':['private'],'replacement_enabled':'true','replacement_ready_state':{},
            'sdp':'private','label':'private'}
        safe=response_policy_failure_receipt(unsafe)
        self.assertEqual({k:v for k,v in safe.items() if k.startswith('replacement_')},
            {'replacement_track':None,'replacement_enabled':None,'replacement_ready_state':None})
        self.assertNotIn('private',json.dumps(safe))
        safe=response_policy_failure_receipt({**unsafe,'detail':'sender_track_changed'})
        self.assertFalse(any(k.startswith('replacement_') for k in safe))

    async def test_start_preserves_target_error_and_only_uses_owned_latched_source_group(self):
        for reason,source_group,expected in [('source_invalidated','decoder','decoder'),
                ('source_disconnected','source_relay_control','source_relay_control'),
                ('relay_disconnected',None,None),('invalidated','decoder',None),
                ('source_invalidated','private-content',None)]:
            with self.subTest(reason=reason,source_group=source_group):
                class Page:
                    def __init__(self,target):self.target=target;self.context=object();self.calls=[]
                    def is_closed(self):return False
                    async def evaluate(self,script,args=None):
                        self.calls.append(script)
                        if script==tx.BIND_TX_JS:return {'owner':args['owner'],'meeting_id':'one'}
                        if script==tx.START_TX_JS:
                            raise RuntimeError('Error: Native TX disconnected or ownership/meeting binding mismatch'
                                '/tx_ready/before_replace_track/not_disposed/'+reason)
                        if script==tx.STOP_TX_JS:return {'cleaned':True}
                        if script==tx.SOURCE_STOP_JS:return {'source_failure_group':source_group}
                        return 'synthetic' if script in (tx.SOURCE_OFFER_JS,tx.TARGET_ANSWER_JS) else {}
                target,source=Page(True),Page(False)
                sink=tx.BrowserTXSink(target,meeting_id='one')
                await sink.bind();await sink.attach_live(source)
                with self.assertRaises(RuntimeError):await sink.start()
                self.assertIn('first_revoke_reason',sink.startup_error)
                self.assertEqual(sink.startup_error['first_revoke_reason'],reason)
                self.assertEqual(sink.startup_error['source_failure_group'],expected)
                self.assertEqual(sink.cleanup_status,'cleaned')
                self.assertFalse(sink.started)
                self.assertEqual(source.calls.count(tx.SOURCE_STOP_JS),1)
                self.assertEqual(target.calls.count(tx.STOP_TX_JS),1)
                self.assertEqual(response_start_receipt(sink.startup_error),sink.startup_error)

    def test_startup_diagnostics_drop_unapproved_values_and_wrong_scope(self):
        base={'phase':'native_output_attach','output_step':'sender_install',
            'output_error_code':'target_not_ready','exception_type':'Error',
            'checkpoint':'private','first_failed_condition':[], 'first_revoke_reason':{},
            'source_failure_group':'private','media':'private'}
        safe=response_start_receipt(base)
        for key in ('checkpoint','first_failed_condition','first_revoke_reason','source_failure_group'):
            self.assertIn(key,safe)
            self.assertIsNone(safe[key])
        self.assertNotIn('private',json.dumps(safe))
        for changed in ({'phase':'ready'},{'output_step':'target_ready'},{'output_error_code':'source_disconnected'}):
            safe=response_start_receipt({**base,**changed})
            self.assertNotIn('checkpoint',safe)
        # Unknown exception text is not a diagnostic protocol and is never persisted.
        for suffix in ('before_replace_track/control_open/private','before_replace_track/private/none',
                'private/control_open/none','before_replace_track/control_open/none/private'):
            error=RuntimeError('Error: Native TX disconnected or ownership/meeting binding mismatch/tx_ready/'+suffix)
            safe=response_start_failure(error,'native_output_attach',output_step='sender_install')
            self.assertNotIn('checkpoint',safe)
            self.assertNotIn('private',json.dumps(safe))


class TXRuntimeCompatibilityTests(unittest.IsolatedAsyncioTestCase):
    async def test_generic_stop_codes_do_not_require_first_failure(self):
        # Check legacy codes before reading any optional diagnostic, including
        # when that field is absent at the Python policy/persistence boundary.
        for mode in ('before','after','pause','unmute','short_circuit'):
            with self.subTest(mode=mode):
                wire=replay('runtime_'+mode)['receipt']
                self.assertFalse(wire['accepted'])
                self.assertEqual(wire['reason'],'owned_identity')
                self.assertEqual(wire['detail'],'revoked_other')
                without_diagnostic={key:value for key,value in wire.items()
                    if key!='tx_first_failure'}
                for receipt in (wire,without_diagnostic):
                    class Frame:
                        async def evaluate(self,*args):return receipt
                    policy=OwnedSenderDualPolicy(Frame(),'one',clock=lambda:0)
                    self.assertFalse(await policy.check())
                    safe=response_policy_failure_receipt(policy.failure_snapshot())
                    self.assertEqual(safe['reason'],'owned_identity')
                    self.assertEqual(safe['detail'],'revoked_other')
                    if receipt is without_diagnostic:
                        self.assertNotIn('tx_first_failure',safe)

    def test_runtime_samples_revocation_ownership_and_cleanup(self):
        # runtime_behavior asserts every sample, decision and cleanup result
        # before returning the same 17 rows used by the hosted raw receipt.
        rows=runtime_behavior()
        self.assertEqual(len(rows),17)
        healthy=replay('runtime_healthy')
        self.assertTrue(healthy['receipt']['accepted'])
        self.assertNotIn('tx_first_failure',healthy['receipt'])
        self.assertNotIn('tx_first_failure',healthy['later'])


class TXRuntimeFailureTests(unittest.IsolatedAsyncioTestCase):
    async def project(self, wire):
        class Frame:
            async def evaluate(self,*args):return wire
        policy=OwnedSenderDualPolicy(Frame(),'one',clock=lambda:0)
        accepted=await policy.check()
        return accepted,response_policy_failure_receipt(policy.failure_snapshot())

    async def test_runtime_first_failure_and_order_reach_persistence(self):
        expected={'before':('observe_before_stats','control_open','invalidated'),
            'after':('observe_after_stats','control_open','invalidated'),
            'pause':('pause','control_open','invalidated'),
            'unmute':('unmute','control_open','invalidated'),
            'guard':('guard','decoder_valid','guard_decoder_invalid'),
            'dual_first':('dual_check','sender_track_match','dual_policy_rejected'),
            'authorize':('dual_authorize','control_open','dual_policy_rejected'),
            'scope':('observe_before_stats','location_match','invalidated'),
            'short_circuit':('observe_before_stats','state_current','invalidated'),
            'decoder_sync':('observe_before_stats','decoder_valid','decoder_failed'),
            'transition':('observe_before_stats','control_open','invalidated'),
            'dual_detail':('dual_check','decoder_input_match','decoder_failed')}
        for mode,(site,condition,reason) in expected.items():
            with self.subTest(mode=mode):
                actual=replay('runtime_'+mode)
                self.assertTrue(actual['authorized'])
                self.assertFalse(actual['receipt']['accepted'])
                accepted,safe=await self.project(actual['receipt'])
                self.assertFalse(accepted)
                diagnostic=safe.get('tx_first_failure')
                self.assertIsNotNone(diagnostic)
                self.assertEqual(diagnostic['site'],site)
                self.assertEqual(diagnostic['first_failed_condition'],condition)
                self.assertEqual(diagnostic['first_revoke_reason'],reason)
                self.assertEqual(diagnostic['sequence_domain'],'target_tx_lifetime')
                self.assertEqual(diagnostic['share'],'unknown')
                self.assertIsNone(diagnostic['share_sequence'])
                self.assertGreater(diagnostic['policy_sequence'],diagnostic['revoke_sequence'])
                if mode=='decoder_sync':
                    self.assertLess(diagnostic['revoke_sequence'],diagnostic['failure_sequence'])
                    self.assertEqual(diagnostic['first_revoke_site'],'event')
                else:
                    self.assertLess(diagnostic['failure_sequence'],diagnostic['revoke_sequence'])
                    self.assertEqual(diagnostic['first_revoke_site'],'event' if mode=='dual_detail' else site)
                self.assertEqual(actual['receipt']['tx_first_failure'],actual['later']['tx_first_failure'])
                self.assertEqual(safe,response_policy_failure_receipt(safe))
                if mode in {'before','after','pause','unmute','short_circuit'}:
                    self.assertEqual(actual['receipt']['detail'],'revoked_other')

    async def test_event_and_diagnostic_loss_keep_unknowns_and_protection(self):
        event=replay('runtime_event')
        _,safe=await self.project(event['receipt'])
        diagnostic=safe.get('tx_first_failure')
        self.assertIsNotNone(diagnostic)
        self.assertEqual(diagnostic['site'],'event')
        self.assertEqual(diagnostic['first_failed_condition'],'unknown')
        self.assertIsNone(diagnostic['failure_sequence'])
        self.assertEqual(diagnostic['first_revoke_reason'],'source_invalidated')
        for mode in ('diagnostic_missing','diagnostic_throw','diagnostic_recovery'):
            actual=replay('runtime_'+mode)
            self.assertTrue(actual['error'])
            self.assertTrue(actual['refused'])
            self.assertTrue(actual['ended'])
            self.assertEqual(actual['after'],[0]*6)
            self.assertNotIn('tx_first_failure',actual['receipt'])

    async def test_illegal_diagnostics_do_not_change_legacy_policy_decision(self):
        wire=replay('runtime_before')['receipt']
        accepted,safe=await self.project(wire)
        self.assertFalse(accepted)
        first=safe.get('tx_first_failure')
        self.assertIsNotNone(first)
        for value in (None,[],{'url':'private'}, {**first,'site':'private'},
                {**first,'failure_sequence':True},{**first,'revoke_sequence':2**53},
                {**first,'share':'ppt'},{**first,'share_sequence':1}):
            with self.subTest(value=value):
                _,projected=await self.project({**wire,'tx_first_failure':value})
                self.assertEqual(projected['reason'],'owned_identity')
                self.assertEqual(projected['detail'],'revoked_other')
                self.assertNotIn('tx_first_failure',projected)
        unknown={**first,'sequence_domain':'unknown','failure_sequence':None,
            'revoke_sequence':None,'policy_sequence':None}
        _,projected=await self.project({**wire,'tx_first_failure':unknown})
        self.assertEqual(projected['tx_first_failure'],unknown)
        class Frame:
            async def evaluate(self,*args):return wire
        policy=OwnedSenderDualPolicy(Frame(),'one',clock=lambda:0)
        await policy.check()
        snapshot=policy.failure_snapshot()
        snapshot['tx_first_failure']['site']='private'
        self.assertEqual(policy.failure_snapshot()['tx_first_failure']['site'],'observe_before_stats')


def runtime_behavior():
    rows={}
    for mode in ('healthy','before','after','pause','unmute','guard','event','dual_first',
            'authorize','scope','short_circuit','decoder_sync','diagnostic_missing','diagnostic_throw','transition','dual_detail','diagnostic_recovery'):
        value=replay('runtime_'+mode)
        for name in ('receipt','later'):
            value[name].pop('tx_first_failure',None)
        assert value['authorized'] and value['before']==[0,.25,-.25,.5,-.5,0]
        assert value['after']==([0,.25,-.25,.5,-.5,0] if mode=='healthy' else [0]*6)
        assert value['receipt']['accepted']==(mode=='healthy')
        assert value['later']==value['receipt']
        assert value['ended'] and not value['remaining']
        assert value['restored']==(mode not in {'scope','dual_first'})
        assert value['replacements']==(1 if mode in {'scope','dual_first'} else 2)
        assert value['refused']==(mode!='healthy')
        assert value['error']==(mode not in {'healthy','guard','event','dual_first','dual_detail','authorize'})
        expected_reason={'healthy':'none','scope':'document_scope','authorize':'owned_decoder'}.get(mode,'owned_identity')
        assert value['receipt']['reason']==expected_reason
        expected_detail={'event':'revoked_source_invalidated','guard':'revoked_guard_decoder_invalid',
            'dual_first':'sender_track_changed','decoder_sync':'revoked_decoder_failed','dual_detail':'decoder_invalid','diagnostic_recovery':'revoked_source_invalidated'}.get(mode,'revoked_other')
        if expected_reason=='owned_identity':assert value['receipt']['detail']==expected_detail
        cleanup_reason={'healthy':'explicit_stop','unmute':'muted','guard':'guard_decoder_invalid',
            'event':'source_invalidated','dual_first':'dual_policy_rejected',
            'authorize':'dual_policy_rejected','decoder_sync':'decoder_failed','dual_detail':'decoder_failed','diagnostic_recovery':'source_invalidated'}.get(mode,'invalidated')
        assert value['cleanup']=={'cleaned':True,'status':'truncated','truncated':True,
            'drained':False,'reason':cleanup_reason}
        rows[mode]=value
    return rows


def runtime_acceptance(phase):
    if phase=='runtime_given':
        value=runtime_behavior()['healthy']
        print(json.dumps({'authorized':value['authorized'],'samples':value['before'],'restored':value['restored']}))
        return
    result=unittest.TestResult()
    unittest.defaultTestLoader.loadTestsFromTestCase(TXRuntimeFailureTests).run(result)
    print(json.dumps({'tests':result.testsRun,'failures':len(result.failures),'errors':len(result.errors),
        'skipped':len(result.skipped),
        'unexpected_failures':sum('AssertionError: unexpectedly None' not in trace for _,trace in result.failures),
        'behavior':runtime_behavior(),'real_meeting':False,'real_media':False}))


def acceptance_behavior():
    """Exact legacy results, asserted identically against both installed products."""
    rows={}
    for mode in ('healthy','healthy_audio','before_replace_track','after_replace_track','final_verify',
            'replacement_null','replacement_original','replacement_audio','replacement_enabled',
            'replacement_ended','replacement_other'):
        value=replay(mode)
        if mode.startswith('replacement_'):
            value['receipt']={key:item for key,item in value['receipt'].items()
                if not key.startswith('replacement_') and key!='tx_first_failure'}
            expected={'receipt':{'accepted':False,'reason':'owned_identity',
                'detail':'revoked_guard_sender_track_changed'},'ended':True,'foreignPreserved':True}
        else:
            if value['error']:
                value['error']=value['error'].split('/tx_ready/',1)[0]
            expected={'error':None if mode.startswith('healthy') else
                'Native TX disconnected or ownership/meeting binding mismatch',
                'pre':{'muted':True,'enabled':False,'replacements':0 if mode=='before_replace_track' else 1},
                'ended':True,'restored':True,'remaining':False}
            if mode=='healthy_audio':
                expected['audio']={'initial':[0]*6,'active':[0,.25,-.25,.5,-.5,0],'muted':[0]*6}
        assert value==expected, 'tx_legacy_behavior_changed'
        rows[mode]=value
    return rows


def acceptance_main(phase):
    """Called by verify.sh, streamed as a fixture with no application overlay."""
    if phase=='given':
        actual=replay('healthy_audio')
        assert actual['error'] is None and actual['pre']=={'muted':True,'enabled':False,'replacements':1}
        assert actual['ended'] and actual['restored'] and not actual['remaining']
        assert actual['audio']=={'initial':[0]*6,'active':[0,.25,-.25,.5,-.5,0],'muted':[0]*6}
        print(json.dumps({'bound':True,'initially_muted':True,'cleanup':True,'synthetic_audio':True}))
    else:
        import sys
        result=unittest.TestResult()
        unittest.TestSuite(unittest.defaultTestLoader.loadTestsFromTestCase(cls) for cls in
            (TXFailureReceiptTests,SourceFailureGroupTests,ReceiptBoundaryTests)).run(result)
        diagnostic_tests={'test_three_install_checkpoints_keep_mute_restore_and_first_error',
            'test_first_false_condition_is_not_a_cleanup_snapshot_or_recheck',
            'test_guard_replacement_is_captured_before_revoke_and_latched',
            'test_source_records_only_observed_first_failure_before_cleanup',
            'test_policy_receipt_crosses_python_and_persistence_allowlists',
            'test_policy_diagnostics_drop_unapproved_values_and_wrong_scope',
            'test_start_preserves_target_error_and_only_uses_owned_latched_source_group',
            'test_startup_diagnostics_drop_unapproved_values_and_wrong_scope'}
        unexpected=sum(not any('.'+name in test.id() for name in diagnostic_tests)
            for test,_ in result.failures)
        # No arbitrary error text, synthetic identifiers, or source data in evidence.
        print(json.dumps({'tests':result.testsRun,'failures':len(result.failures),
            'errors':len(result.errors),'skipped':len(result.skipped),
            'unexpected_failures':unexpected,
            'behavior':acceptance_behavior(),'real_media':False,'real_meeting':False}))


if __name__=='__main__':
    import sys
    (runtime_acceptance if sys.argv[1].startswith('runtime_') else acceptance_main)(sys.argv[1])
