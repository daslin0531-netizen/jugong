"""Portable, offline review. This CLI imports neither the device nor a model SDK."""
import argparse
import json
from pathlib import Path

from trial_csv import load_trials
from tuning import TuningReview

APP = Path(__file__).resolve().parent
DEFAULT = APP.parent / 'profiles' / 'pitch2.json'


def case(data, title, **constraints):
    advisor = TuningReview(data)
    result = advisor.screen(constraints)
    top = advisor.leaders(result)
    selected = top[0] if len(top) == 1 else None
    status = 'matched' if selected is not None else ('tie' if top else 'no_match')
    next_kp = advisor.gap(result)
    if selected is not None:
        row = advisor.audit(selected, result)['evidence']
        repeats = '每档仅一次，缺少重复验证。' if all(r['repeats']==1 for r in result['rows']) else ''
        metric = {'rmse':'位置 RMSE','peak':'峰值指令','p95':'P95 误差'}[result['metric']]
        summary = (f"符合限制的记录中，Kp {selected} 的{metric}最低。"
                   f"RMSE {row['rmse']:.6g} {'码' if data['unit']=='counts' else data['unit']}，指令峰值 {row['peak']}，"
                   f"触限 {row['hits']} 个采样点。{repeats}")
    elif top:
        summary = '有多个档位并列，需补充取舍标准。并列 Kp 为 ' + '、'.join(map(str,top)) + '。'
    else:
        summary = '没有已测档位同时满足所有要求。保留原约束，先补足证据。'
    if data['synthetic']:
        summary = '模拟样例。' + summary
    return dict(result, title=title, status=status, selected=selected, next_kp=next_kp,
                summary=summary, tied=top if len(top)>1 else [])


def scenarios(data):
    cases = [
        case(data, '优先跟准目标', goal='tracking'),
        case(data, '跟准且不触限', goal='tracking', avoid_limit=True),
        case(data, '多留指令余量', goal='headroom'),
        case(data, '减少大误差', goal='tail'),
    ]
    if data['device']=='pitch2' and data['condition']=='slow_8000' and data['unit']=='counts':
        cases.append(case(data, '误差与触限都要管', goal='tracking', avoid_limit=True, max_rmse=800))
    cases.append(case(data, '至少两次验证', goal='tracking', min_repeats=2))
    return cases


def make_page(data, custom=None):
    cases = ([dict(custom)] if custom else []) + scenarios(data)
    report = dict(dataset=data, cases=cases)
    # Store full precision for editable limits. Formatting happens at display time.
    raw = json.dumps(report, ensure_ascii=False, allow_nan=False, separators=(',',':'))
    safe = raw.replace('&',r'\u0026').replace('<',r'\u003c').replace('>',r'\u003e')
    source = (APP / 'review_template.html').read_text('utf8')
    if source.count('__REVIEW_DATA__') != 1:
        raise ValueError('invalid review template')
    return source.replace('__REVIEW_DATA__',safe)


def main():
    p = argparse.ArgumentParser(description='Read-only trial evidence review, without model or hardware')
    p.add_argument('--profile', type=Path, default=DEFAULT)
    p.add_argument('--goal', choices=list(TuningReview.GOALS))
    p.add_argument('--max-peak', type=float)
    p.add_argument('--max-rmse', type=float)
    p.add_argument('--avoid-limit', action='store_true')
    p.add_argument('--min-repeats', type=int, default=1)
    p.add_argument('--audit', type=float, help='check a candidate under the same constraints')
    p.add_argument('--html', type=Path, help='new offline .html file, never overwrites a file')
    args = p.parse_args()
    if not args.goal and (args.max_peak is not None or args.max_rmse is not None
                          or args.audit is not None or args.avoid_limit or args.min_repeats!=1):
        p.error('specify --goal for constraints or audit')
    try:
        data = load_trials(args.profile, full_precision=True)
        review = TuningReview(data)
        output = dict(mode='offline_tools', evidence=review.inspect())
        result = None
        if args.goal:
            options = {k:v for k,v in vars(args).items()
                       if k in ('goal','max_peak','max_rmse','min_repeats','avoid_limit') and v is not None}
            result = case(data, '我的限制', **options)
            output['result'] = result
            if args.audit is not None:
                output['audit'] = review.audit(args.audit,result)
        else:
            output['question'] = '优先跟准目标、减少大误差，还是保留电流指令余量？'
        if args.html:
            if args.html.suffix.lower() != '.html':
                p.error('output must be a new .html file')
            page = make_page(data,result)
            with args.html.open('x',encoding='utf8',newline='\n') as f:
                f.write(page)
        print(json.dumps(output, ensure_ascii=False, allow_nan=False, indent=2))
    except (ValueError,OSError) as exc:
        p.error(str(exc))


if __name__ == '__main__':
    main()
