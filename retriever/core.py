"""Streaming normalization, explicit dictionary matching, resource admission."""
import hashlib
import json
import re
import shutil
import unicodedata
from pathlib import Path
import psutil

ROOT = Path(__file__).resolve().parents[1]
MODEL = 'sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2'

# Construction spellings from the team definition and example (용례_전체 #614).
# They select the dictionary entry. Its competing senses remain available.
PHRASE_VARIANTS = {'야차': ('야차 뜨다', '야차 뜨자', '야차 뜰래', '야차 뜨실')}

def norm(text: str) -> str:
    return ' '.join(unicodedata.normalize('NFC', text).split())

def uid(*parts: str) -> str:
    return hashlib.sha256('\0'.join(parts).encode()).hexdigest()

def jsonl(path):
    if Path(path).exists():
        with open(path) as f:
            for line in f:
                if line.strip(): yield json.loads(line)

def tokens(text):
    words = re.findall(r'[가-힣A-Za-z0-9]+', norm(text).lower())
    return words + [w[i:i+2] for w in words for i in range(len(w)-1)] or ['<empty>']

def admission(rows: int, raw_bytes: int = 0, root=ROOT):
    if rows < 0 or raw_bytes < 0: raise ValueError('negative estimate')
    # Conservative allowance for HNSW, SQLite, metadata and journal duplication.
    disk = raw_bytes * 3 + rows * (384*4*4 + 8192)
    ram = 2*1024**3 + min(rows,32)*128*384*16
    available = psutil.virtual_memory().available
    free = shutil.disk_usage(root).free
    result = dict(rows=rows, estimated_disk_bytes=disk, estimated_ram_bytes=ram,
                  available_ram_bytes=available, free_disk_bytes=free)
    if free < disk + 1024**3 or available < ram:
        raise MemoryError(json.dumps(result))
    return result

class Detector:
    def __init__(self, terms):
        self.forms=[]
        for t in terms:
            forms = [t['canonical_form'], *t.get('variants', [])]
            for phrase in PHRASE_VARIANTS.get(t['canonical_form'], ()):
                forms.extend((phrase, phrase.replace(' ', '')))
            for f in dict.fromkeys(forms):
                self.forms.append((unicodedata.normalize('NFC', f),t))
    def detect(self, sentence: str):
        # Normalize each grapheme-like Hangul cluster, retaining original offsets.
        clusters=[]
        for i,c in enumerate(sentence):
            if clusters and (unicodedata.combining(c) or '\u1160' <= c <= '\u11ff'):
                clusters[-1][0]+=c; clusters[-1][2]=i+1
            else: clusters.append([c,i,i+1])
        chars=[]; spans=[]
        for c,a,b in clusters:
            n=unicodedata.normalize('NFC',c); chars.extend(n); spans.extend([(a,b)]*len(n))
        text=''.join(chars); found=[]
        particles={'은','는','이','가','을','를','도','에','와','과','로','으로','만','의','이다','라고','처럼','에서','까지','부터',
                   '야','이야','이네','네','예요','이에요','입니다'}
        for f,t in self.forms:
            for m in re.finditer(re.escape(f), text):
                a,b=m.span()
                if a and text[a-1].isalnum(): continue
                suffix=re.match(r'[가-힣A-Za-z0-9]+', text[b:])
                if suffix and suffix.group() not in particles: continue
                found.append((a,b,t,f))
        accepted=[]
        # A grouped heading may explicitly list another entry's canonical word
        # as a variant. Prefer that word's own entry on an equal-length match.
        for a,b,t,f in sorted(found,key=lambda x:(-(x[1]-x[0]),x[0],x[3]!=x[2]['canonical_form'])):
            if any(a<e and b>s for s,e,_,_ in accepted): continue
            accepted.append((a,b,t,f))
        return [dict(surface_form=sentence[spans[a][0]:spans[b-1][1]],canonical_form=t['canonical_form'],
                     term_id=t['term_id'],start=spans[a][0],end=spans[b-1][1],
                     match_type='canonical' if f==t['canonical_form'] else 'variant',
                     dictionary_registered=True,reference_meaning=t.get('meaning'))
                for a,b,t,f in sorted(accepted)]
