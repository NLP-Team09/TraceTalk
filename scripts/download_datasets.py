"""Download only 10k rows via Dataset Viewer; resumable local page cache."""
import json, time, urllib.request
from pathlib import Path
BASE='https://datasets-server.huggingface.co/rows?dataset=huggingface-KREW/KoCulture-Dialogues&config=default&split=train'

def download(limit=10000):
    root=Path('data/raw/koculture'); root.mkdir(parents=True,exist_ok=True)
    count=0; total=None
    for offset in range(0,limit,100):
        path=root/f'{offset:06d}.json'
        if not path.exists():
            url=BASE+f'&offset={offset}&length={min(100,limit-offset)}'
            for attempt in range(3):
                try:
                    with urllib.request.urlopen(url,timeout=90) as r: page=json.load(r)
                    break
                except Exception:
                    if attempt==2: raise
                    time.sleep(2**attempt)
            time.sleep(3)
            tmp=path.with_suffix('.tmp'); tmp.write_text(json.dumps(page,ensure_ascii=False)); tmp.replace(path)
        page=json.loads(path.read_text()); total=page['num_rows_total']; count+=len(page['rows'])
        if offset%1000==0: print(f'download {count}/{min(total,limit)}',flush=True)
        if offset+len(page['rows'])>=total: break
    report={'downloaded_rows':count,'total_rows':total,'columns':[f['name'] for f in page['features']], 'url':BASE}
    Path('reports').mkdir(exist_ok=True)
    Path('reports/dataset.json').write_text(json.dumps(report,indent=2)); print(report)
if __name__=='__main__': download()
