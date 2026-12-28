# @author 署名：406464 — 大肥鱼 @ DeepSeek Harness
"""Check recorded #1377 behavior without rewriting VERIFYING as LEASED."""
import argparse
import json
from pathlib import Path
import re
import sys
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parent
SOURCE = "b119a20ddcfab148993a9d7297d2f939de071ed0"


def unique(fields):
    data = dict(fields)
    if len(data) != len(fields):
        raise ValueError('duplicate key')
    return data


def require(condition):
    if not condition:
        raise ValueError('inconsistent evidence')


def fields(row, **expected):
    require(isinstance(row, dict))
    for key, val in expected.items():
        require(key in row and type(row[key]) is type(val) and row[key] == val)


def read(path):
    raw = path.read_bytes()
    require(len(raw) < 131072 and b'\0' not in raw)
    return json.loads(raw.decode('utf-8-sig'), object_pairs_hook=unique,
                      parse_constant=lambda _: require(False))


def snapshot(row, enabled, returned):
    fields(row, node="VERIFYING", api_status="VERIFYING", api_epoch=None,
           quota_occupied=not returned, can_release_after_submit=enabled and not returned,
           verification_locked=True, verifier_accepted=True, quota_released_early=returned,
           pending=True, active_leases=int(not returned), solving_count=0, verifying_count=1,
           remaining_leases=int(returned))
    require(type(row["epoch"]) is int and row["epoch"] > 0)


def utc(value):
    require(type(value) is str)
    stamp=datetime.fromisoformat(value)
    require(stamp.tzinfo==timezone.utc)
    return stamp


def alias(value):
    require(type(value) is str and re.fullmatch(r"[a-f0-9]{24}",value))
    return value


def same_binding(candidate, expected):
    require(type(candidate) is dict and set(candidate)==set(expected))
    fields(candidate,**expected)


def verify_binding(row,returned,aliases):
    fields(row,submitter_active=1,peer_active=0,job_status="DONE",job_rows=1,
           terminal_occupied=False,terminal_locked=False)
    fields(row['private_read_denied'],sibling=-32003,peer=-32003)
    roles=row['roles']
    agents=row['registered_agents']
    require(type(agents) is list and len(agents)==2 and alias(agents[0])!=alias(agents[1]))
    require(alias(roles["submitter"])==alias(roles["sibling"])!=alias(roles["peer"]))
    tasks,nodes=row['task_aliases'],row['node_aliases']
    require(type(tasks) is list and type(nodes) is list and len(tasks)==len(nodes)==3)
    job=row['initial']
    fields(job,operation='submit_proof',node=nodes[0],task=tasks[0],member=roles['submitter'],
           agent=agents[0],epoch=row['before']['epoch'])
    require(set(job)=={'job','node','task','agent','submission','digest','request',
                       'member','operation','version','epoch'})
    require(type(job['version']) is int and job['version']>0)
    # A request digest may legitimately recur for equal proof text.
    alias(job["digest"])
    fresh=[alias(i) for i in tasks+nodes+[job['job'],job['submission'],job['request']]]
    require(len(set(fresh))==len(fresh) and not aliases.intersection(fresh))
    aliases.update(fresh)
    for other in [row['replay'],row['before']['binding'],row['settled']]:
        same_binding(other,job)
    if returned:
        fields(row['return_denied'],sibling=-32003,peer=-32003)
        fields(row,return_jobs=[job["job"]]*2,return_nodes=[job["node"]]*2)
        same_binding(row['released']['binding'],job)
        same_binding(row['pending_after_grant'],job)
        for ref in [row['control_pre'],row['control_post']]:
            fields(ref,node=nodes[1],owner=agents[0],epoch=row['control_epoch'],status='LEASED')
    else:
        require(not set(row).intersection({'return_jobs','return_nodes','return_denied',
            'released','pending_after_grant','control_pre','control_post','control_preserved'}))


def check_reconnect(doc):
    fields(doc,base=SOURCE,target="upstream-1377")
    require(utc(doc['started'])<utc(doc['ended']))
    fields(doc['private_read_denied'],sibling=-32003,peer=-32003)
    fields(doc['disconnect'],old_session_rejected=True,peer_read_rejected=True,
           new_session_read_rejected=True,owner_read_passed=True,control='OPEN',
           original_before='VERIFYING',original_after='VERIFIED',job='DONE')
    front=doc["initial"]
    fields(front,operation="submit_proof")
    require(type(front['epoch']) is int and front['epoch']>0)
    require(type(front['version']) is int and front['version']>0)
    for k in ('job','node','task','agent','submission','request','digest','member'):
        alias(front[k])
    for name in ['replay','owner_lookup','settled']:
        same_binding(doc[name],front)


def check(doc, enabled):
    fields(doc, format_version=4, enabled=enabled, member_limit=1,
           host_commit=SOURCE, distinct_accounts=2, agents=2)
    require(re.fullmatch("[a-f0-9]{64}", doc["binary_sha256"]))
    cases = ([('release', False), ('release', False), ('release', True), ('wait', False)]
             if enabled else [('legacy', False), ('disabled', True)])
    require(len(doc['trials']) == len(cases))
    seen = set()
    aliases = set()
    start = utc(doc['started'])
    previous = start
    actors = None
    for index, (row, (choice, negative)) in enumerate(zip(doc['trials'], cases, strict=True), 1):
        returned = choice == 'release'
        fields(row, choice=choice, trial=index, negative=negative,
               before_submit="LEASE_LIMIT_REACHED", pre_release="INSTANCE_BUSY",
               peer="status=VERIFYING", forced_takeover="status=VERIFYING",
               other_granted=returned, third_eligible_after_release=True,
               terminal="OPEN" if negative else "VERIFIED")
        require(row['started'] not in seen and previous <= utc(row['started']) < utc(row['ended']) <= utc(doc['ended']))
        previous=utc(row['ended'])
        actor=(row['roles'],row['registered_agents'])
        require(actors is None or actors==actor)
        actors=actor
        verify_binding(row,returned,aliases)
        seen.add(row['started'])
        snapshot(row['before'],enabled,False)
        if returned:
            fields(row, unauthorized_releases_denied=2, concurrent_release_identical=True,
                   overflow='LEASE_LIMIT_REACHED', control_preserved=True)
            snapshot(row['released'],enabled,True)
            require(row['released']['epoch']==row['before']['epoch'])
            require(type(row['control_epoch']) is int and row['control_epoch']>0)
        else:
            fields(row,post_settlement_grant=True)
            require('released' not in row)
        if choice=='disabled':
            fields(row,disabled_refusal=True)
        if negative:
            fields(row,**{'class':'PROOF_REJECTED'})
        else:
            fields(row,original_author_credit=1)
    leaves = [item['outcome'] for item in doc['lean'] if item['stage']=='leaf']
    failures = [item['outcome'] for item in doc['lean'] if item['stage']=='rejection']
    require(leaves==['passed']*(len(cases)-1) and failures==['failed'])
    require(not any(item['stage']=='blocked' for item in doc['lean']))
    payments = [item['kind'] for item in doc['lean'] if item['stage']=='accepted' and item['kind'] in ('leaf','rejection')]
    require(payments==['rejection' if bad else 'leaf' for _,bad in cases])
    require(len([item for item in doc['lean'] if item['stage']=='glue' and item['outcome']=='passed'])>=3*len(cases))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder",type=Path,nargs="?",default=ROOT)
    folder=parser.parse_args().folder
    try:
        a,b=read(folder/'default.json'),read(folder/'enabled.json')
        check(a,False)
        check(b,True)
        require(a['binary_sha256']==b['binary_sha256'])
        reconnect=read(folder/'reconnect.json')
        check_reconnect(reconnect)
        require(len({r['initial']['job'] for r in a['trials']+b['trials']+[reconnect]})==7)
    except (TypeError, ValueError, KeyError, IndexError, OSError, RecursionError):
        print('INCONCLUSIVE: inconsistent, missing or invalid evidence')
        return 1
    print('PASS: 6 recorded cases, 3 voluntary returns, 3 waits, no takeover, independent identities, retry and reconnect bindings')
    return 0


if __name__=='__main__':
    sys.exit(main())
