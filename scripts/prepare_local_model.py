"""Prepare the supplied GGUF for Ollama; no venv, Python package installs, or BGE downloads.
Run explicitly. --download-ollama downloads only the teammate-pinned binary archive.
--register talks to an already running localhost Ollama but does not generate text.
"""
from __future__ import annotations
import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import tarfile
import urllib.request
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
PROJECT=ROOT
RUNTIME=PROJECT/'_mac_runtime'
OLLAMA_VERSION='v0.40.4'
OLLAMA_SHA256='a4ceae4b2aaf18df37ebcbfb56ba3a37a87838631112d66c2be07268693c8d58'
MODEL='tracetalk-student-v1'
NAME=MODEL+'.gguf'


def sha256(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as f:
        for chunk in iter(lambda:f.read(1024**2),b''): h.update(chunk)
    return h.hexdigest()


def prepare(parts_dir):
    sums={name:digest for digest,name in (line.split() for line in (PROJECT/'model/SHA256SUMS').read_text().splitlines() if line.strip())}
    target=RUNTIME/'pkg'/MODEL; target.mkdir(parents=True,exist_ok=True)
    final=target/NAME
    if final.exists():
        if sha256(final)!=sums[NAME]: raise ValueError('기존 GGUF checksum mismatch; original file left untouched')
        print('기존 GGUF 재사용',final)
    else:
        parts=[Path(parts_dir)/(NAME+'.part-'+p) for p in ['aa','ab']]
        if any(not p.is_file() for p in parts): raise FileNotFoundError('ZIP에서 받은 가중치 조각 두 개가 필요합니다: '+str(parts_dir))
        required=sum(p.stat().st_size for p in parts)
        # Merged file + possible Ollama copy + 1GiB reserve.
        if shutil.disk_usage(ROOT).free < required*2+1024**3: raise OSError('모델 준비/등록을 위한 디스크 여유가 부족합니다.')
        for part in parts:
            if sha256(part)!=sums[part.name]: raise ValueError('조각 checksum mismatch: '+str(part))
        temp=final.with_suffix('.tmp')
        with temp.open('wb') as out:
            for part in parts:
                with part.open('rb') as source: shutil.copyfileobj(source,out,length=1024**2)
        if sha256(temp)!=sums[NAME]: raise ValueError('합친 GGUF checksum mismatch; 임시 파일 확인 필요')
        temp.replace(final)
        print('GGUF checksum 확인 완료',final)
    for name in ['Modelfile','MANIFEST.json']: shutil.copy2(PROJECT/'model'/name,target/name)
    return target


def download_binary():
    if platform.system()!='Darwin' or platform.machine()!='arm64': raise RuntimeError('다운로드 helper는 Apple Silicon Mac 전용입니다.')
    binary=RUNTIME/'ollama/ollama'
    if binary.is_file(): print('기존 Ollama 재사용',binary); return binary
    archive=RUNTIME/'tmp/ollama-darwin.tgz'; archive.parent.mkdir(parents=True,exist_ok=True)
    if not archive.exists():
        tmp=archive.with_suffix('.download')
        with urllib.request.urlopen('https://github.com/ollama/ollama/releases/download/'+OLLAMA_VERSION+'/ollama-darwin.tgz',timeout=120) as response,tmp.open('wb') as out:
            shutil.copyfileobj(response,out,length=1024**2)
        tmp.replace(archive)
    if sha256(archive)!=OLLAMA_SHA256: raise ValueError('Ollama archive checksum mismatch; 설치 중단')
    binary.parent.mkdir(parents=True,exist_ok=True)
    with tarfile.open(archive) as tar: tar.extractall(binary.parent,filter='data')
    if not binary.is_file(): raise FileNotFoundError('다운로드 archive에서 예상 Ollama 실행 파일을 찾지 못했습니다.')
    print('Ollama 준비 완료',binary)
    return binary


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--parts-dir',type=Path,default=PROJECT/'release')
    p.add_argument('--download-ollama',action='store_true')
    p.add_argument('--register',action='store_true')
    a=p.parse_args()
    if a.download_ollama: download_binary()
    package=prepare(a.parts_dir)
    if a.register:
        candidate=RUNTIME/'ollama/ollama'
        binary=str(candidate) if candidate.is_file() else shutil.which('ollama')
        if not binary: raise RuntimeError('Ollama 실행 파일이 없습니다. --download-ollama로 준비하세요.')
        with urllib.request.urlopen('http://127.0.0.1:11435/api/version',timeout=3) as response: json.load(response)
        env={**os.environ,'OLLAMA_MODELS':str(RUNTIME/'models'),'OLLAMA_HOST':'127.0.0.1:11435','OLLAMA_NO_CLOUD':'1'}
        subprocess.run([binary,'create',MODEL,'-f',str(package/'Modelfile')],env=env,cwd=package,check=True)
        print('모델 등록 완료. 텍스트 추론은 실행하지 않았습니다.')
    else: print('다음: bash scripts/serve_model.sh → 다른 터미널에서 --register 실행')
if __name__=='__main__': main()
