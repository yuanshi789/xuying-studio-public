"""Lossless OCR prompt transport; canonical metadata stays on validated disk."""
import argparse
from copy import deepcopy
import json
from pathlib import Path

import desktop_ocr_source as source
import dense_video_ocr as dense
import media_tools as media
from compact_evidence import evidence_id

FLAG='originalDesktopPromptCompact'
PROFILE='desktop-dense-compact-prompt-v2'
NOTICE=(source.NOTICE+' 全部slot原样保留，空observations仅表示该采样无OCR；text逐条保留，未合并异文。'
        '每条frameId是已登记的canonical原PNG引用编号。bbox/路径/完整SHA在程序已核验的磁盘索引，'
        '不能把OCR当事实。verifiedFrameRoot与每slot的exactBasename均已逐项核验，直接拼接即可查看原PNG，'
        '无需先运行resolver、不需要重新抽帧。直接调用本会话的view_image工具，'
        'path=verifiedFrameRoot+"/"+exactBasename；一次并行查看选中的多个已登记原PNG，'
        '逐张读取工具返回的原图内容；resolver仅为可选复核工具。')


def enabled(request):
    value=request.get(FLAG,False)
    source.require(type(value) is bool,'Compact desktop prompt flag must be boolean')
    if value:
        precomputed=request.get('originalDesktopOCR',False)
        automatic=request.get('originalDesktopDenseAuto',False)
        source.require(type(precomputed) is bool and type(automatic) is bool
            and precomputed != automatic, 'Compact prompt requires exactly one desktop source provider')
        source.require(request.get('kind')=='original'
            and request.get('originalFactDecisions') is True and request.get('originalLeanAuthorBody') is True
            and all(request.get(key,False) is False for key in ('originalJointAuthor',
                'originalNativeFramePresentation','originalSubtitleStripNavigation')),
            'Compact prompt requires explicit desktop lean profile')
    return value


def frame_locations(projected,run_dir=None):
    """Exact native names only; optionally verify each real run-local path."""
    frames=projected['frames'];episode=projected['episode']
    source.require(frames,'Compact frame paths missing')
    root=Path(frames[0]['file']).parent
    source.require(root.is_absolute() and '..' not in root.parts,'Compact frame root invalid')
    if run_dir is not None:
        run_root=Path(run_dir).resolve(strict=True)
        expected=dense.check_output_path(run_root,f'evidence/ep-{episode}')
        source.require(root==expected,'Compact frame root leaves current episode')
    basenames=[]
    for slot,frame in enumerate(frames):
        path=Path(frame['file']);name=f"frame-dense-{slot:04d}-{frame['sha256'][:16]}.png"
        source.require(path.is_absolute() and '..' not in path.parts and path.parent==root
            and path.name==name and str(path)==frame['file'] and frame['episode']==episode
            and evidence_id(frame)==frame['evidenceId'],'Compact exact frame path mapping invalid')
        if run_dir is not None:
            source.require(source.source_path(path,run_root)==path,'Compact canonical frame path changed')
        basenames.append(name)
    return str(root),basenames


def model_index(projected):
    """No sorting, merging, text editing or time rounding; format only."""
    frames,rows=projected['frames'],projected['navigation']
    source.require(len(frames)==len(rows) and frames,'Compact slot/frame count mismatch')
    frame_root,basenames=frame_locations(projected)
    slots=[];ids=set()
    for slot,(frame,row) in enumerate(zip(frames,rows)):
        identifier=evidence_id(frame)
        source.require(row['slot']==slot and row['frameId']==identifier and frame['evidenceId']==identifier
            and row['actualTimeSeconds']==frame['timeSeconds'] and row['file']==frame['file']
            and row['sha256']==frame['sha256'] and frame['episode']==projected['episode']
            and identifier not in ids,'Compact canonical frame binding mismatch')
        ids.add(identifier)
        observations=[[obs['text'],obs['confidence'],obs['route']] for obs in row['observations']]
        slots.append([slot,row['actualTimeSeconds'],identifier,observations,basenames[slot]])
    return {'profile':PROFILE,'episode':projected['episode'],'recognitionStatus':'unverified-ocr',
        'notice':NOTICE,'coverage':projected['coverage'],
        'verifiedFrameRoot':frame_root,
        'columns':['slot','actualTimeSeconds','frameId','observations','exactBasename'],
        'observationColumns':['text','confidence','route'],'slots':slots}


def registry_path(run_dir,episode):
    return dense.check_output_path(Path(run_dir).resolve(),f'evidence/ep-{episode}/dense-compact-registry.json')


def persist(projected,run_dir,content_binding,check):
    index=model_index(projected)
    frame_root,basenames=frame_locations(projected,run_dir)
    value={'profile':PROFILE,'runDir':str(Path(run_dir).resolve()),'contentBinding':content_binding,
        'episode':projected['episode'],'indexFileSHA256':projected['indexFileSHA256'],
        'engineProfileId':projected['engineProfileId'],'authorizedSource':deepcopy(projected['authorizedSource']),
        'frames':deepcopy(projected['frames']),'navigation':deepcopy(projected['navigation']),
        'verifiedFrameRoot':frame_root,'exactBasenames':basenames,
        'modelIndexSHA256':dense.digest(index)}
    value['sha256']=dense.digest(value)
    source.require(len(json.dumps(value,ensure_ascii=False,allow_nan=False).encode())<=dense.MAX_JSON_BYTES,
                   'Compact registry capacity exceeded')
    target=registry_path(run_dir,projected['episode']);check()
    if target.exists():
        source.require(json.loads(target.read_text(),object_pairs_hook=source.no_duplicates)==value,
                       'Compact registry cache binding changed')
    else:media.write_json(target,value)
    return index


def resolve(manifest,identifier,check=lambda:None):
    """Return the existing exact canonical PNG; never extracts or rebinds IDs."""
    source.require(isinstance(identifier,str),'Compact frame ID must be text')
    parts=identifier.split(':')
    source.require(len(parts)==4 and parts[0]=='frame' and parts[1].isdigit(),'Compact frame ID invalid')
    episode=int(parts[1]);run_dir=Path(manifest['runDir']).resolve(strict=True)
    target=registry_path(run_dir,episode);check()
    source.require(0<target.stat().st_size<=dense.MAX_JSON_BYTES,'Compact registry capacity invalid')
    value=json.loads(target.read_text(),object_pairs_hook=source.no_duplicates)
    source.digest_checked(value,'compact registry')
    source.require(value['profile']==PROFILE and value['runDir']==str(run_dir) and value['episode']==episode
                   and source.sha(value['contentBinding']),'Compact registry run binding mismatch')
    frame_root,basenames=frame_locations(value,run_dir)
    source.require(value['verifiedFrameRoot']==frame_root and value['exactBasenames']==basenames,
                   'Compact registry direct path mapping changed')
    video=next((v for v in manifest['videos'] if v['episode']==episode),None)
    source.require(video is not None,'Compact frame episode not authorized')
    original=source.source_path(video['path'],manifest['sourceRoot'])
    source.require(dense.source_identity(original,video['sha256'])==value['authorizedSource'],
                   'Compact original source changed')
    matches=[frame for frame in value['frames'] if frame['evidenceId']==identifier]
    source.require(len(matches)==1,'Compact frame ID missing or ambiguous')
    frame=matches[0]
    source.require(frame['episode']==episode and frame['videoSha256']==video['sha256']
                   and evidence_id(frame)==identifier,'Compact frame canonical binding invalid')
    actual=source.source_path(frame['file'],run_dir)
    source.require(dense.file_sha(actual)==frame['sha256'],'Compact canonical PNG changed')
    sidecar=source.source_path(actual.with_suffix('.json'),run_dir)
    source.require(json.loads(sidecar.read_text(),object_pairs_hook=source.no_duplicates)==frame,
                   'Compact frame sidecar changed')
    check()
    return deepcopy(frame)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--context',type=Path,required=True)
    parser.add_argument('--frame-id',required=True)
    args=parser.parse_args()
    manifest=json.loads(args.context.read_text(),object_pairs_hook=source.no_duplicates)
    source.require(args.context.name=='media-context.json'
                   and args.context.parent.resolve()==Path(manifest['runDir']).resolve(),
                   'Compact context must be the current run media-context')
    print(json.dumps(resolve(manifest,args.frame_id),ensure_ascii=False))


if __name__=='__main__':main()
