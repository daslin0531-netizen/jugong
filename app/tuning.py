"""Read-only evidence, constraints and candidate audit. No hardware dependencies.
Bundled unchanged into the isolated CAM session by desktop_link.session_source.
"""
import math


class TuningReview:
    """One independent review per conversation. A proposal is never an output."""
    PATHS = ('/inspect_trials', '/screen_trials', '/audit_candidate')
    GOALS = {'tracking': 'rmse', 'headroom': 'peak', 'tail': 'p95'}
    PROMPT = (
        '用户问如何调、选哪档或下一步验证什么时，先调用 inspect_tuning_trials，看设备、工况、单位和覆盖范围。'
        '如果设备、负载或轨迹与用户所问不一致，说明需要同工况数据，不沿用旧结论。'
        '没有明确优化目标时，先问更在意跟踪误差、大误差还是电流指令余量，不要默认一个最佳值。'
        '有目标时，把用户实际说的限制传给 screen_tuning_trials；不能自行增加或放松门槛。'
        '跟准用 tracking，保留电流指令余量用 headroom，关注大误差用 tail。不要把“不触顶”理解成允许等于上限。'
        '根据返回的实测证据自行挑选一个符合目标的候选，再调用 audit_tuning_candidate 验证。'
        '遇到并列就说明并列，无可行值就说明哪条限制排除了哪些档位。'
        '用户追问未测值时可调用审核工具查证覆盖，注明只是假设，不能报预测数字或声称已经改善。'
        '若限制互相冲突且两条实测记录在误差与指令余量上各有优势，可从未测清单中选两者之间的一档，调用核验工具后说明补测能回答什么问题。'
        '缺少重复试验就先说明需重复验证。不要假定 Kp 与误差成线性关系，不得推断未测档位的表现。'
        '有实测候选时只播报核验支持的值，附一条定量依据与一个代价。'
        '每档仅一次时说明是单次记录；合成样例必须标明模拟。只代表当前数据，不能声称全局最优。'
        'show_reply 会按本轮核验回执校正数值播报，返回 speak 时以其为准。'
        '不要输出内心推理、工具名或指令，不以分析结果调用提案，不将历史值当成当前值。'
    )

    def __init__(self, data):
        self.data = data
        self.reset()

    def reset(self):
        self.last = None
        self.seen = False
        self.receipt = None

    @classmethod
    def definitions(cls, tool):
        """Use the same JSON contracts on the CAM and in portable integrations."""
        specs = (
            ('inspect_tuning_trials', 'inspect_trials', '列出同工况试验、指标单位与未覆盖档位。只读。', {}, []),
            ('screen_tuning_trials', 'screen_trials', '按本轮明确目标与限制筛选，返回证据和淘汰原因。省略未提及的约束。', {
                'goal': {'type':'string', 'enum':list(cls.GOALS)},
                'avoid_limit': {'type':'boolean', 'description':'要求电流指令不触顶时为 true'},
                'max_peak': {'type':'number','minimum':0,'description':'峰值指令绝对值上限，含等号'},
                'max_rmse': {'type':'number','minimum':0,'description':'RMSE 上限，含等号'},
                'min_repeats': {'type':'integer','minimum':1,'maximum':24},
            }, ['goal']),
            ('audit_tuning_candidate', 'audit_candidate', '用本轮筛选条件核验你选择的一个 Kp。未测值只查证据缺口，不会写入。', {
                'kp':{'type':'number','minimum':0}}, ['kp']),
        )
        ret = []
        for name, route, description, properties, required in specs:
            item = tool(name, route, description, properties)
            item['parameters'].update(required=required, additionalProperties=False)
            ret.append(item)
        return ret

    @staticmethod
    def _number(v):
        return type(v) in (int, float) and 0 <= v <= 1e15 and math.isfinite(v)

    def inspect(self):
        d = self.data
        seen = sorted({r['kp'] for r in d['trials']})
        return dict(device=d['device'], condition=d['condition'], unit=d['unit'],
                    command_limit=d['limit'], measured=seen,
                    unmeasured=sorted(set(d['allowed']) - set(seen)),
                    trials=len(d['trials']), synthetic=d['synthetic'],
                    scope='同工况历史记录，仅比较已测值。peak 是电流指令绝对峰值，非实际耗电。')

    def screen(self, args):
        """Treat hard limits as constraints, never as soft score penalties."""
        if not isinstance(args, dict) or set(args) - {'goal','max_peak','max_rmse','avoid_limit','min_repeats'}:
            raise ValueError('unknown constraint')
        goal = args.get('goal')
        avoid = args.get('avoid_limit', False)
        minimum = args.get('min_repeats', 1)
        if not isinstance(goal,str) or goal not in self.GOALS or type(avoid) is not bool:
            raise ValueError('goal / avoid_limit')
        if type(minimum) is not int or not 1 <= minimum <= 24:
            raise ValueError('min_repeats')
        for key in ('max_rmse','max_peak'):
            if key in args and not self._number(args[key]):
                raise ValueError(key)
        d = self.data
        rows = []
        for kp in sorted({r['kp'] for r in d['trials']}):
            group = [r for r in d['trials'] if r['kp'] == kp]
            row = {k:max(r[k] for r in group) for k in ('rmse','p95','peak')}
            row.update(kp=kp, repeats=len(group), hits=sum(r['hits'] for r in group),
                       samples=sum(r['n'] for r in group))
            why = []
            if kp not in d['allowed']:
                why.append('不在该设备的分析范围内')
            if len(group) < minimum:
                why.append(f'只有 {len(group)} 次记录，至少需 {minimum} 次')
            if avoid and (row['hits'] or row['peak'] >= d['limit']):
                why.append(f"电流指令触及上限 {d['limit']}")
            for field,label in [('peak','指令峰值'),('rmse','RMSE')]:
                cap = args.get('max_'+field)
                if cap is not None and row[field] > cap:
                    why.append(f'{label} 超过 {cap} 的限制')
            row['reasons'] = why
            rows.append(row)
        return dict(goal=goal, metric=self.GOALS[goal],
                    max_peak=args.get('max_peak'), max_rmse=args.get('max_rmse'),
                    avoid_limit=avoid, min_repeats=minimum, rows=rows,
                    rule='先满足全部限制，再最小化目标列。重复试验每个指标取最差值，hits 为触限样本数之和。')

    @staticmethod
    def leaders(result):
        good = [r for r in result['rows'] if not r['reasons']]
        if not good:
            return []
        key = result['metric']
        best = min(r[key] for r in good)
        return [r['kp'] for r in good if r[key] == best]

    def gap(self, result):
        """Prioritise new evidence *inside* a trade-off interval. No predicted performance."""
        known = [r for r in result['rows'] if r['kp'] in self.data['allowed']]
        if result['min_repeats'] > 1 and any(r['repeats'] < result['min_repeats'] for r in known):
            return None
        options = []
        for a,b in zip(known,known[1:]):
            metric = 'p95' if result['metric']=='p95' else 'rmse'
            if (a[metric]-b[metric])*(a['peak']-b['peak']) >= 0:
                continue
            for k in self.data['allowed']:
                if a['kp'] < k < b['kp']:
                    options.append((bool(a['reasons']) == bool(b['reasons']),
                                    -(b['kp']-a['kp']),abs(2*k-a['kp']-b['kp']),k))
        return min(options)[-1] if options else None

    def audit(self, kp, result):
        if not self._number(kp):
            raise ValueError('kp')
        d = self.data
        if kp not in d['allowed']:
            return dict(status='outside', kp=kp, note='超出分析范围。')
        row = next((r for r in result['rows'] if r['kp']==kp),None)
        if not row:
            known = sorted({r['kp'] for r in result['rows']})
            return dict(status='untested', kp=kp, below=max((v for v in known if v<kp),default=None),
                        above=min((v for v in known if v>kp),default=None),
                        note='未测，仅为补测假设，无性能结论。')
        if row['reasons']:
            return dict(status='excluded', kp=kp, reasons=row['reasons'])
        top = self.leaders(result)
        state = 'not_best' if kp not in top else ('tie' if len(top)>1 else 'supported')
        return dict(status=state, kp=kp, best_measured=top, metric=result['metric'],
                    evidence=row, trial_ids=[r['id'] for r in d['trials'] if r['kp']==kp],
                    note='仅限已测工况和给定目标。单次采样不代表重复试验。')

    def finish(self, text):
        """Ground the numeric readout in the model's audited choice, not its free text."""
        result, check, seen = self.last, self.receipt, self.seen
        self.reset()
        if not seen:
            return text
        if result is None:
            return '请先确认工况。更看重跟踪误差、大误差，还是电流指令余量？'
        label = '模拟样例' if self.data['synthetic'] else '本次工况'
        eligible = self.leaders(result)
        if not eligible:
            if result['min_repeats'] > 1 and all(r['repeats']<result['min_repeats'] for r in result['rows']):
                return f"{label}各档都未达到要求的 {result['min_repeats']} 次独立试验，需补充验证。"
            causes = list(dict.fromkeys(reason for r in result['rows'] for reason in r['reasons']))
            detail = '、'.join(causes[:2])
            response = f"{label}没有已测值满足全部要求。限制涉及{detail}。"
            if check and check['status']=='untested' and check['below'] is not None and check['above'] is not None:
                response += f"可以补测中间档 Kp {check['kp']}，能否兼顾还未知。"
            return response
        if not check:
            return f"{label}已筛选，候选尚未核验，暂不建议具体数值。"
        kp = check['kp']
        status = check['status']
        if status=='untested':
            return f"{label}下 Kp {kp} 没有实测数据，只能作为补测假设。"
        if status=='tie':
            return f"{label}有多个已测值并列，请补充取舍标准。"
        if status!='supported':
            return f"{label}下 Kp {kp} 未通过本轮目标核验，无法据此推荐。"
        row = check['evidence']
        goal = {'peak':'优先留出指令余量','rmse':'优先跟准目标','p95':'优先减少大误差'}[result['metric']]
        unit = '码' if self.data['unit']=='counts' else self.data['unit']
        repeats = '仅测一次。' if row['repeats']==1 else '按各项最差值核对。'
        choice = '仅此档符合限制' if sum(not r['reasons'] for r in result['rows'])==1 else '在已测档位中领先'
        risk = '触及限幅' if row['hits'] else '未触及限幅'
        extra = f"，P95 为 {row['p95']}{unit}" if result['metric']=='p95' else ''
        return (f"{label}{goal}，Kp {kp} {choice}。跟踪误差均方根约 {row['rmse']:.5g}{unit}{extra}，"
                f"指令峰值 {row['peak']}，{risk}。{repeats}")

    def call(self, path, args):
        if not isinstance(args,dict) or path not in self.PATHS:
            raise ValueError('request')
        if not self.data:
            return {'ok':False,'error':'没有可用的试验数据。'}, '尚未加载实测记录'
        common = dict(ok=True, source='synthetic' if self.data['synthetic'] else 'historical',
                      read_only=True, condition=self.data['condition'])
        if path == '/inspect_trials':
            self.reset()
            if args:
                raise ValueError('no arguments')
            self.seen = True
            d = self.inspect()
            return dict(common, **d), f"载入 {d['trials']} 次试验，覆盖 {len(d['measured'])} 档。"
        if not self.seen:
            raise ValueError('inspect first')
        if path == '/screen_trials':
            self.last = self.receipt = None
            result = self.screen(args)
            self.last = result
            eligible = sum(not r['reasons'] for r in result['rows'])
            return dict(common, **result, eligible=eligible), f"筛选 {result['metric']}，{eligible} 档符合限制。"
        if self.last is None or set(args) != {'kp'}:
            raise ValueError('screen before audit')
        self.receipt = None
        receipt = self.audit(args['kp'],self.last)
        self.receipt = receipt
        label = {'outside':'范围外','untested':'尚无实测','excluded':'不满足限制',
                 'not_best':'另有更优实测','tie':'并列','supported':'有数据支持'}[receipt['status']]
        return dict(common, **receipt), f"核对 Kp {args['kp']}，{label}。"
