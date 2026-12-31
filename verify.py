"""Offline audit. Python 3.10+ standard library only."""
from pathlib import Path
import hashlib, json, csv, math
if not __debug__: raise RuntimeError('Do not run this verifier with -O')
root=Path(__file__).resolve().parent
data=json.loads((root/'app/web/twin/replay/v5.json').read_text('utf8'))
stats=[]
for k in ('10','20'):
    path=root/data['run']/f'motion_kp{k}.csv'
    assert hashlib.sha256(path.read_bytes()).hexdigest()==data['provenance']['motion_csv']['kp'+k]
    rows=list(csv.DictReader(path.read_text('utf8').splitlines()))
    replay=data['kps'][k]
    assert len(replay['rows'])==len(rows)
    for row,frame in zip(rows,replay['rows']):
        assert int(row['tick'])-int(rows[0]['tick'])==frame['t']
        assert (int(row['pos']),int(row['p2_pt']),int(row['p2_cur']))==(frame['pos'],frame['pt'],frame['cur'])
    active=[a for a in rows if a['state'] in ('1','2','3')]
    assert all(a['kp']==k for a in active)
    e=[abs(int(a['pos'])-int(a['p2_pt'])) for a in active]
    rmse=math.sqrt(sum(v*v for v in e)/len(e))
    peak=max(abs(int(a['p2_cur'])) for a in active)
    m=replay['metrics']
    assert (round(rmse,1),max(e),peak)==(m['position_rmse'],m['position_max_error'],m['max_current'])
    print(k,'samples',len(e),'RMSE',round(rmse,1),'max_error',max(e),'peak_current_command_raw',peak)
    print('  P95 (nearest rank)', sorted(e)[math.ceil(.95*len(e))-1],
          'within 800', sum(v<=800 for v in e), '/',len(e),
          'at current command limit',sum(abs(int(a['p2_cur']))==4000 for a in active))
    stats.append(rmse)
print('RMSE reduction %.2f%%' % (100*(1-stats[1]/stats[0])))
for name,events in [('voice-9',['/p2_offer True','P2_CONFIRMED 10 9','P2_ACK 9 1','P2_VERIFIED 10 9 1','/p2_offer True','P2_CONFIRMED 9 10','P2_VERIFIED 9 10 2']),('session-20',['/v5_motion True','/p2_offer False','P2_OFFER 10 20','P2_CONFIRMED 10 20','P2_ACK 20 1','P2_VERIFIED 10 20 1','P2_RAM_READ 20 1'])]:
    text=(root/'evidence'/(name+'.txt')).read_text('utf8')
    for event in events:
        _,sep,text=text.partition(event)
        assert sep,event
    print(name,'ordered events OK')


# Validate the exact samples shown in the single-file browser replay and the
# static historical results returned to the model. Do not import device code.
import ast, re
html=(root/'app/web/twin/demo.html').read_text('utf8')
chart=json.loads(re.search(r'<script type="application/json" id="samples">(.*?)</script>',html)[1])
tree=ast.parse((root/'app/cam_app.py').read_text('utf8'))
measurements=next(ast.literal_eval(n.value) for n in tree.body if isinstance(n,ast.Assign)
                  and any(isinstance(t,ast.Name) and t.id=='V5_MEASUREMENTS' for t in n.targets))
archive=json.loads((root/'app/v5_measurements.json').read_text('utf8'))
assert archive['run']==measurements['run']==data['run']
assert archive['firmware_rev']==measurements['firmware_rev']==data['firmware_rev']==5
for k in ('10','20'):
    with (root/data['run']/f'motion_kp{k}.csv').open(encoding='utf8',newline='') as f:
        rows=[{a:int(v) for a,v in r.items()} for r in csv.DictReader(f)]
    active=[r for r in rows if r['state'] in (1,2,3)]
    for row,fr in zip(rows,data['kps'][k]['rows']):
        assert (row['base'],row['state'],row['ver'],row['fw'],row['p2_v'])==(fr['raw_base'],fr['state'],fr['ver'],fr['fw'],fr['v'])
    t0=active[0]['tick']
    assert chart[k]==[[r['tick']-t0,r['p2_pt']-r['base'],r['pos']-r['base'],r['p2_cur']] for r in active]
    e=[abs(r['p2_pt']-r['pos']) for r in active]
    summary=dict(duration_ms=active[-1]['tick']-t0,
                 position_rmse=round(math.sqrt(sum(v*v for v in e)/len(e)),1),
                 position_mae=round(sum(e)/len(e),1),position_max_error=max(e),
                 peak_excursion_counts=max(abs(r['pos']-r['base']) for r in active),
                 max_abs_speed=max(abs(r['p2_v']) for r in active),
                 max_current=max(r['p2_cur'] for r in active),
                 min_current=min(r['p2_cur'] for r in active),
                 final_error=rows[-1]['pos']-active[0]['base'])
    assert summary==measurements['results'][k]
    assert archive['results'][k]==data['kps'][k]['metrics']
    assert all(summary[x]==archive['results'][k][x] for x in summary)
events=(root/'evidence/session-20.txt').read_text('utf8').splitlines()
start=next(int(s.split()[0]) for s in events if '/p2_offer False' in s)
end=next(int(s.split()[0]) for s in events if 'P2_OFFER 10 20' in s)
assert end-start==19335
print('HTML samples and MiniCPM-o 5 history checked. Failed offer to later proposal: 19.335 s.')
