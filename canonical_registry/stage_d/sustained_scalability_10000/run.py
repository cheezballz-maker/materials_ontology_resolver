"""One sealed cohort, one growing fixture, verified sequential checkpoints."""
import argparse
from collections import Counter,defaultdict
from contextlib import closing
import json
from pathlib import Path
import subprocess
import sys
import time
from canonical_registry.identity_sufficiency.contract import digest
from canonical_registry.stage_d.operational_optimization.instrumentation import percentiles
from canonical_registry.stage_d.operational_optimization.compare import chemical_decision
from canonical_registry.stage_c import fixture
from .baseline import ROOT,BASE,OP,read,atomic,sha,implementation
from .execution import Supervisor,recover_orphan
from .lease import FileLease

CHECKPOINTS=(1000,2500,5000,7500,10000)

def keyfile(key):return key.replace(':','_')+'.json'

def summaries(number,manifest,results,measurements,initializations,checkpoint_seconds,replay_seconds):
    population={s['key']:s for s in manifest['selection'][:number]};by_source={};by_population={}
    def counts(keys):
        rows=[results[k] for k in keys if k in results];failed=[k for k in keys if k not in results]
        return {'attempted':len(keys),'completed':len(rows),'exact':sum(r['status']=='RESOLVED_SUBSTANCE' for r in rows),
            'chemical_concept':sum(r['status']=='RESOLVED_CHEMICAL_CONCEPT' for r in rows),
            'unresolved':sum(r['status']=='UNRESOLVED' for r in rows),'operational_failures':len(failed),
            'created':sum(r['outcome']=='NEW_SUBSTANCE_CREATED' for r in rows),
            'reused':sum(r['outcome']=='EXISTING_SUBSTANCE_REUSED' for r in rows),
            'aliases':sum(bool(r['exact_alias']) for r in rows),
            'review_holds':sum(r['qualification']['eligibility']=='REVIEW_HOLD' for r in rows),
            'qualified_but_not_admitted':sum(r['qualification']['eligibility']=='CANDIDATE_READY' and r['status']!='RESOLVED_SUBSTANCE' for r in rows)}
    for source in ('CosIng','ChEBI'):
        by_source[source]=counts([k for k,s in population.items() if s['domain']==source])
        for group in ('original_1000','additional_9000'):
            by_population[source+'/'+group]=counts([k for k,s in population.items() if s['domain']==source and s['population']==group])
    total=counts(list(population));assert total['attempted']==total['completed']+total['operational_failures']
    timing={};all_measurements=[m for k,m in measurements.items() if k in population]
    for status in ('RESOLVED_SUBSTANCE','UNRESOLVED'):
        timing[status]=percentiles([m['stages']['creation_or_reuse_transaction']['inclusive'] for k,m in measurements.items()
            if k in population and k in results and results[k]['status']==status and 'creation_or_reuse_transaction' in m.get('stages',{})])
    processing=sum(m.get('process_seconds',0.) for m in all_measurements)
    stages={}
    for m in all_measurements:
        for label,entry in m.get('stages',{}).items():
            row=stages.setdefault(label,{'calls':0,'inclusive':0.,'exclusive':0.,'reported_overlap':False})
            row['calls']+=entry['calls'];row['inclusive']+=entry['inclusive'];row['exclusive']+=entry.get('exclusive',0.)
            row['reported_overlap']|=entry.get('reported_by_existing_operation',False)
    peak={key:max([0,*[m.get('worker_peaks',{}).get(key,0) for m in all_measurements]]) for key in ('python','java','tree')}
    seal=read(ROOT/'run/start.json');elapsed=time.time()-seal['started_at']
    retry_failures=[f for m in all_measurements for f in m.get('failures',[])]
    return {'checkpoint':number,'totals':total,'by_source':by_source,'by_population':by_population,
        'measured_processing_seconds':processing,'end_to_end_seconds':elapsed,
        'records_per_measured_processing_minute':60*total['completed']/processing if processing else None,
        'latency':timing,'stages':stages,'peak_rss':peak,'initializations':initializations,
        'checkpoint_seconds':checkpoint_seconds,'replay_seconds':replay_seconds,
        'unmeasured_reconciled_decisions':sum('process_seconds' not in m for m in all_measurements),
        'source_translation_seconds':sum(m.get('translation_seconds',0.) for m in all_measurements),
        'retry_failure_events':retry_failures,'worker_restarts':sum(bool(m.get('failures')) for m in all_measurements),
        'python_io_delta':{key:sum(m.get('io_delta',{}).get(key,0) for m in all_measurements) for key in
            ('read_bytes','read_count','write_bytes','write_count','other_bytes','other_count')}}

def verify_checkpoint(number,controller,manifest,results,measurements,initializations):
    controller.stop();folder=ROOT/'checkpoints'/str(number);folder.mkdir(parents=True,exist_ok=True)
    t=time.perf_counter()
    with (folder/'verification.log').open('w',encoding='utf8') as out:
        proc=subprocess.run([sys.executable,'-B','-X','utf8','-m',__package__+'.verification',str(number)],stdout=out,stderr=subprocess.STDOUT,timeout=1800)
    assert proc.returncode==0,'CHECKPOINT_DOCUMENTARY_OR_INTEGRITY_FAILURE:'+str(number)
    verification_seconds=time.perf_counter()-t
    controller.start();initializations.extend(controller.initializations[-1:])
    permit,concepts,_=fixture.open_fixture(ROOT/'run/fixture');cache=Path(controller.config['cache'])
    files=(permit.path,concepts.path,cache);before={str(p):sha(p) for p in files}
    t=time.perf_counter();replayed=0
    for item in manifest['selection'][:number]:
        key=item['key']
        if key not in results:continue
        packet=read(ROOT/'run/packets'/keyfile(key))
        actual,meta,_=controller.submit(item,packet=packet)
        assert meta.get('reconciled') and digest(chemical_decision(actual))==digest(chemical_decision(results[key])),key
        replayed+=1
    replay_seconds=time.perf_counter()-t
    assert before=={str(p):sha(p) for p in files},'REPLAY_MUTATED_REGISTRY_CONCEPT_OR_CACHE'
    atomic(folder/'replay.json',{'pass':True,'records':replayed,'seconds':replay_seconds,'unchanged_files':before,
        'fresh_worker_initialized_before_replay':True,'committed_checkpoint_checked_before_each_retry':True})
    summary=summaries(number,manifest,results,measurements,initializations,verification_seconds,replay_seconds)
    verify=read(folder/'source_integrity.json');summary['growth']=verify['growth']
    summary['cross_domain_reuse']=sum(len(r['members'])-1 for r in read(folder/'cross_domain_reuse.json') if r['cross_domain'])
    summary['registry_bytes']=permit.path.stat().st_size;summary['derived_cache_bytes']=cache.stat().st_size
    summary['verified']=True;summary['all_records_completed']=summary['totals']['completed']==number
    summary['integrity_and_replay_pass']=True
    atomic(folder/'metrics.json',summary)
    atomic(folder/'verified.json',{'pass':True,'records_attempted':number,'records_completed':replayed,
        'registry_sha256':before[str(permit.path)],'manifest_sha256':sha(ROOT/'cohort/manifest.json'),
        'metrics_sha256':sha(folder/'metrics.json'),'source_integrity_sha256':sha(folder/'source_integrity.json')})
    print('VERIFIED_CHECKPOINT',number,summary['totals'],'PROCESSING',round(summary['measured_processing_seconds'],2),flush=True)

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--until',type=int,choices=CHECKPOINTS,default=10000);args=parser.parse_args()
    manifest=read(ROOT/'cohort/manifest.json');config=read(ROOT/'run/config.json')
    assert sha(ROOT/'cohort/manifest.json')==read(ROOT/'cohort/seal.json')['sha256']==config['manifest_sha256']
    assert implementation()==config['implementation']
    with FileLease(ROOT/'run/owner.lock'):
        recover_orphan(ROOT/'run/config.json')
        start=ROOT/'run/start.json'
        if not start.exists():atomic(start,{'started_at':time.time(),'manifest_sha256':sha(ROOT/'cohort/manifest.json')})
        controller=Supervisor(ROOT/'run/config.json');results={};measured={};initializations=[];consecutive=0;recent=[]
        try:
            controller.start();initializations.append(controller.initializations[-1])
            for index,item in enumerate(manifest['selection'][:args.until],1):
                key=item['key'];resultfile=ROOT/'run/decisions'/keyfile(key);metricfile=ROOT/'run/timings'/keyfile(key)
                failurefile=ROOT/'run/operational_failures'/keyfile(key)
                if resultfile.exists():
                    results[key]=read(resultfile)
                    if metricfile.exists():measured[key]=read(metricfile)
                elif failurefile.exists():
                    measured[key]=read(failurefile);recent.append(True);consecutive+=1
                else:
                    packetfile=ROOT/'run/packets'/keyfile(key)
                    packet=read(packetfile) if packetfile.exists() else None
                    result,measurement,packet=controller.submit(item,packet=packet)
                    measurement.update(key=key,ordinal=index,domain=item['domain'],population=item['population'])
                    if result:
                        result.pop('checkpoint_replay',None);results[key]=result;atomic(resultfile,result);atomic(metricfile,measurement)
                        consecutive=0;recent.append(False)
                    else:
                        assert measurement['operational_status']=='FAILED_NOT_CHEMICALLY_ADJUDICATED'
                        atomic(failurefile,measurement);consecutive+=1;recent.append(True)
                    measured[key]=measurement
                atomic(ROOT/'run/progress.json',{'attempted':index,'completed':len(results),'last_key':key,
                    'counts':dict(Counter(r['status'] for r in results.values())),'updated_at':time.time()})
                if consecutive>=controller.limits['consecutive_failure_stop'] or sum(recent[-100:])>=controller.limits['rolling_failure_stop']:
                    raise RuntimeError('SYSTEMATIC_OPERATIONAL_FAILURE_STOP')
                if index%25==0:print('PROGRESS',index,key,dict(Counter(r['status'] for r in results.values())),flush=True)
                if index in CHECKPOINTS:
                    if not (ROOT/'checkpoints'/str(index)/'verified.json').exists():
                        verify_checkpoint(index,controller,manifest,results,measured,initializations)
            print('SUSTAINED_EXECUTION_FINISHED',args.until,len(results),flush=True)
        except BaseException as exc:
            atomic(ROOT/'run/stopped.json',{'reason':type(exc).__name__,'message':str(exc),
                'completed':len(results),'last_verified':max([0,*[n for n in CHECKPOINTS if (ROOT/'checkpoints'/str(n)/'verified.json').exists()]]),
                'no_chemical_policy_or_reference_labels_changed':True})
            raise
        finally:controller.stop()

if __name__=='__main__':main()
