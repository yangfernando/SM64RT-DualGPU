"""Plot same-phase medians from the adaptive GI sweep without third-party packages."""
import argparse
import csv
import math
from pathlib import Path
from statistics import median
from xml.sax.saxutils import escape

from .common import manifest_file
from .performance import CAMERA_PERIOD, read_replay


def sweep_plot(manifest):
    report = read_replay(manifest)
    config = report['inputs']
    stream = 'pose-stream' in config['modes']
    reference = 'adaptive-wide' if stream else 'bottom25fast'
    dynamic = 'pose-stream' if stream else 'adaptive-wide' if 'adaptive-wide' in config['modes'] else 'adaptive'
    period = CAMERA_PERIOD.get(config['replay'])
    if (not period or config['frames'] % period or not {dynamic,reference} <= config['modes'].keys()):
        raise ValueError(f'需要包含 {dynamic} 和 {reference} 的完整运动周期回放')
    start = config['warmup']
    data = {}
    for mode in (reference, dynamic):
        buckets = [[] for _ in range(period)]
        for run in report['per_mode'][mode]['rounds']:
            if not run['passes'] or run['passes']['same_frame_ready_pairs'] != config['frames']:
                raise ValueError('缺少同帧就绪时间对')
            path = manifest_file(manifest, run['file'])
            with path.open(encoding='utf-8-sig') as f, path.with_suffix('.passes.csv').open(encoding='utf-8-sig') as p:
                for i, (frame, row) in enumerate(zip(csv.DictReader(f), csv.DictReader(p))):
                    if i < start:
                        continue
                    gap = abs(float(row['master_ready_ms']) - float(row['worker_ready_ms']))
                    first = (float(row['worker_ready_ms'])-float(row['worker_gi_end_ms']) if stream
                             else 100*int(row['worker_rows'])/config['height'])
                    buckets[(i-start) % period].append((first,gap,float(frame['frame_ms'])))
        data[mode] = [tuple(map(median,zip(*samples))) for samples in buckets]

    svg = ['<svg xmlns="http://www.w3.org/2000/svg" width="1080" height="795" viewBox="0 0 1080 795">',
           '<title>镜头变化时的 GI 分区与帧时间对照</title>',
           '<rect width="100%" height="100%" fill="#fafbfc"/>',
           '<g font-family="Segoe UI,Microsoft YaHei,sans-serif" fill="#132b42">']
    def label(x,y,text,size=15,anchor='start',weight=400):
        svg.append(f'<text x="{x}" y="{y}" text-anchor="{anchor}" font-size="{size}" '
                   f'font-weight="{weight}">{escape(str(text))}</text>')

    def line(x1,y1,x2,y2,color='#dbe3eb',style=''):
        svg.append(f'<path d="M{x1} {y1}L{x2} {y2}" stroke="{color}" {style}/>')

    def x(i):
        return round(88+948*i/(period-1),2)

    label(44,45,'相机预测和分批回传的实测效果' if stream else '镜头变化时的 GI 分区与帧时间',26,weight=700)
    label(44,77,f'{manifest.parent.name}   /   {config["width"]} × {config["height"]}   /   '
                f'每个点为三轮共 {config["frames"]*3//period} 个周期的同位置中位数')
    palette = {reference:'#bc5825', dynamic:'#006e85'}
    names = ('原动态分区','预测与分批回传') if stream else ('固定底部 25%','动态分区')
    for (mode,color),left,title in zip(palette.items(),(695,890),names):
        line(left,40,left+29,40,color,'stroke-width="4"')
        label(left+37,46,title,16,weight=600)
    metric = ('副卡 GI 结束至主卡导入完成 (ms)',0.1) if stream else ('副卡行数占比 (%)',5)
    for panel,(title,step) in enumerate((metric,('两卡就绪时差绝对值 (ms)',1),('整帧时间 (ms)',2))):
        top = 147 + 213*panel
        values = [sample[panel] for series in data.values() for sample in series]
        lo = 0 if panel == 1 or (stream and panel == 0) else math.floor(min(values)/step)*step
        tick = max(step,math.ceil((max(values)-lo)/4/step)*step)
        label(44,top-19,title,17,weight=600)
        for j in range(5):
            y = top + 36*(4-j)
            line(88,y,1036,y)
            label(73,y+5,f'{lo+j*tick:g}',14,'end')
        for i in range(period):
            if (start+i) and (start+i)%(period//2) == 0:
                line(x(i),top,x(i),top+144,'#687c91','stroke-dasharray="5 4"')
                if panel == 0:
                    label(x(i),top-17 if x(i)>340 else top+20,'切镜',14,'middle' if i else 'start')
        for mode,color in palette.items():
            points = ' '.join(f'{x(i)},{top+144-36*(v[panel]-lo)/tick:.2f}' for i,v in enumerate(data[mode]))
            svg.append(f'<polyline points="{points}" stroke="{color}" fill="none" stroke-width="2.6" '
                       'stroke-linejoin="round"/>')
    for i in [*range(0,period-1,period//10),period-1]:
        label(x(i),745,i,14,'middle')
    label(562,777,f'相对计时起点的帧号（每 {period} 帧重复）',15,'middle')
    return '\n'.join([*svg,'</g></svg>',''])


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('manifest',type=Path)
    cli.add_argument('output',type=Path)
    args = cli.parse_args()
    result = sweep_plot(args.manifest)
    with args.output.open('x',encoding='utf-8') as out:
        out.write(result)
