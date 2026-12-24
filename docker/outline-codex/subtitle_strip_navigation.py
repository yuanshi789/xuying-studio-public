"""Lossless crops of decoded JPEG pixels, source-bound navigation only.

No OCR, dialogue correction, factual claims or model calls. Existing full
frames remain the only admissible image references. All ASR windows survive;
unsupported/oversized input blocks explicitly instead of silently dropping it.
"""
from copy import deepcopy
import json
import math
from pathlib import Path
import tempfile
from PIL import Image,ImageDraw
import media_tools as media
import validation as v

PROFILE='subtitle-strip-navigation-v2-source-versions'
SCOPE='subtitle-strip-navigation'
MAX_VIDEO_SECONDS=600
MAX_ASR_FILES=16
MAX_SEGMENTS=600
MAX_SAMPLES=600
MAX_NATIVE_FRAME_PIXELS=3840*2160
MAX_PAGE_PIXELS=3840*2400
ROWS_PER_PAGE=3
LABEL_HEIGHT=24
PROMPT=('\n对白段字幕裁片：下方PNG页按原JPEG解码像素裁取底部28%，未缩放；'
 '只是导航，不是原始证据，OCR未参与，不把ASR文字校正或升级为事实。'
 '原字幕文字与ASR可能不同；逐格看字并回查对应fullframe确认发话者、动作、旁白和回忆归属。'
 '所有页都已附图，编号/时间/裁框可回查完整原图；引用仍选真实frame/subtitle编号，不能引用页PNG。'
 'ASR漏段、长段内字幕变化、语音/字幕时间偏移、无对白动作仍需原画面与尾段检查，不宣称全片剧情覆盖。')

def _number(value):return type(value) in {int,float} and math.isfinite(value)

def plan(manifest,episode,documents,check):
 check();video=next(row for row in manifest['videos'] if row['episode']==episode)
 if not isinstance(documents,list) or len(documents)>MAX_ASR_FILES:raise ValueError('字幕导航ASR文件数超过支持上限，不得静默截断')
 duration=video['durationSeconds']
 if not _number(duration) or not 0<duration<=MAX_VIDEO_SECONDS:raise ValueError('字幕导航视频范围超过明确支持上限，不能丢段')
 inputs=[];moments={};segment_count=0;seen=set()
 for doc in sorted(documents,key=lambda row:row['file']):
  check();path=media.safe_path(doc['file'],Path(manifest['runDir']))
  payload=json.loads(path.read_text())
  if str(path) in seen:raise ValueError('字幕导航原ASR来源路径重复，不能重复计段')
  seen.add(str(path))
  if (doc.get('kind')!='subtitle' or doc.get('episode')!=episode or doc.get('sha256')!=media.sha256(path)
    or doc.get('data')!=payload or payload.get('episode')!=episode or payload.get('videoSha256')!=video['sha256'] or payload.get('source')!='asr'):
   raise ValueError('字幕导航原ASR文件/视频/集号/SHA不匹配')
  segments=payload.get('segments')
  if not isinstance(segments,list):raise ValueError('ASR段必须是完整数组')
  inputs.append({'file':str(path),'sha256':doc['sha256']})
  for index,segment in enumerate(segments):
   check();segment_count+=1
   if segment_count>MAX_SEGMENTS:raise ValueError('字幕导航段数量超过明确支持上限，不能静默截断')
   if not isinstance(segment,dict):raise ValueError('ASR段结构无效')
   start,end,text=segment.get('start'),segment.get('end'),segment.get('text')
   if not _number(start) or not _number(end) or not isinstance(text,str) or not 0<=start<=end<=duration+.1:
    raise ValueError('ASR段时间范围无效')
   windows=max(1,math.ceil((end-start)/4))
   for window in range(windows):
    stamp=round(start+(end-start)*(window+.5)/windows,3)
    if not 0<=stamp<duration:raise ValueError('字幕导航毫秒采样点超出原视频，不得静默改时间')
    refs=moments.setdefault(stamp,[])
    refs.append({'sourceFile':str(path),'sourceSha256':doc['sha256'],'segmentIndex':index,
      'start':start,'end':end,'windowIndex':window,'windowCount':windows})
    if len(moments)>MAX_SAMPLES:raise ValueError('字幕导航采样超过明确上限，不能丢段')
 if not inputs:raise ValueError('字幕导航缺原始ASR；不能用OCR或假字幕替代')
 return {'profile':PROFILE,'classification':'derived_navigation','episode':episode,
  'videoSha256':video['sha256'],'durationSeconds':duration,'sourceStat':video.get('sourceStat'),
  'sources':inputs,'segments':segment_count,'samples':[{'timeSeconds':stamp,'sourceSegments':refs} for stamp,refs in sorted(moments.items())],
  'rowsPerPage':ROWS_PER_PAGE,'labelHeight':LABEL_HEIGHT,'cropRule':'bottom-28-percent-native-JPEG-decoded-pixels'}

def _png(path,image,check,run_root):
 path=media.safe_path(path,run_root,exists=False)
 path.parent.mkdir(parents=True,exist_ok=True);check()
 path=media.safe_path(path,run_root,exists=False)
 with tempfile.NamedTemporaryFile(dir=path.parent,prefix='.strip-',suffix='.png',delete=False) as f:temporary=Path(f.name)
 try:
  image.save(temporary,format='PNG');check();temporary.replace(path)
 finally:temporary.unlink(missing_ok=True)


def validate_index(index,expected,manifest,episode,check):
 if (not isinstance(index,dict) or index.get('binding')!=v.digest(expected)
   or index.get('version')!='v2-'+v.digest(expected)
   or index.get('plan')!=expected or index.get('sha256')!=v.digest({k:x for k,x in index.items() if k!='sha256'})):
  raise ValueError('字幕导航缓存来源/范围/profile/SHA改变，不能沿用')
 known={row['file']:row for row in media.collect_frames(Path(manifest['runDir']),manifest)}
 if len(index.get('frames',[]))!=len(expected['samples']):raise ValueError('字幕导航缺原帧')
 for sample,row in zip(expected['samples'],index['frames']):
  check();frame=row['frame'];path=media.safe_path(frame['file'],Path(manifest['runDir']))
  if (known.get(str(path))!=frame or frame.get('episode')!=episode or frame.get('videoSha256')!=expected['videoSha256']
    or frame.get('timeSeconds')!=sample['timeSeconds'] or frame.get('sha256')!=media.sha256(path)
    or row.get('sourceSegments')!=sample['sourceSegments']):raise ValueError('字幕导航原帧绑定或采样点不一致')
  with Image.open(path) as image:
   box=[0,math.floor(image.height*.72),image.width,image.height]
   if row.get('cropBox')!=box:raise ValueError('字幕裁框或原尺寸改变')
   crop=media.safe_path(row['crop'],Path(manifest['runDir']))
   if row.get('cropSha256')!=media.sha256(crop):raise ValueError('字幕裁片缓存SHA不匹配')
   with Image.open(crop) as derived:
    original=image.convert('RGB').crop(box)
    if derived.size!=original.size or derived.convert('RGB').tobytes()!=original.tobytes():raise ValueError('字幕裁片像素被缩放或改变')
 count=0
 for page in index.get('pages',[]):
  check();path=media.safe_path(page['file'],Path(manifest['runDir']))
  if page.get('sha256')!=media.sha256(path):raise ValueError('字幕联系图SHA不匹配')
  with Image.open(path) as image:
   if list(image.size)!=page.get('size'):raise ValueError('字幕联系图尺寸改变')
   for tile in page['tiles']:
    if tile.get('frameIndex')!=count or tile.get('crop')!=index['frames'][count]['crop']:raise ValueError('字幕联系图缺格/重排')
    crop=Image.open(media.safe_path(tile['crop'],Path(manifest['runDir']))).convert('RGB')
    x,y=tile['xy'];actual=image.crop((x,y,x+crop.width,y+crop.height)).convert('RGB')
    if actual.tobytes()!=crop.tobytes():raise ValueError('字幕联系图格像素改变')
    count+=1
 if count!=len(expected['samples']):raise ValueError('字幕联系图未完整呈现全部采样')
 return deepcopy(index)


def version_directory(expected,manifest,episode,check):
 """Additive immutable source sets select a new navigation-only version.

 Old plan/index bytes stay untouched. An ASR addition cannot erase or replace
 an already bound source, and corrupted recorded plans fail closed. No
 current/latest pointer or model tool authority is created.
 """
 root=media.safe_path(Path(manifest['runDir'])/'evidence'/f'ep-{episode}'/'subtitle-strips',
                      Path(manifest['runDir']),exists=False)
 current={row['file']:row['sha256'] for row in expected['sources']}
 for previous_directory in sorted(root.glob('v2-*')):
  check();previous_directory=media.safe_path(previous_directory,Path(manifest['runDir']),exists=False)
  path=media.safe_path(previous_directory/'plan.json',Path(manifest['runDir']),exists=False)
  if not path.exists():continue
  path=media.safe_path(path,Path(manifest['runDir']))
  old=json.loads(path.read_text())
  if (not isinstance(old,dict) or old.get('profile')!=PROFILE
    or path.parent.name!='v2-'+v.digest(old)
    or any(old.get(key)!=expected.get(key) for key in ('episode','videoSha256','durationSeconds','sourceStat'))
    or not isinstance(old.get('sources'),list)):
   raise ValueError('字幕导航旧版本来源/原片/profile/计划绑定无效，不能覆盖或静默丢弃')
  seen=set()
  for source in old['sources']:
   if (not isinstance(source,dict) or set(source)!={'file','sha256'} or source['file'] in seen
     or current.get(source['file'])!=source['sha256']):
    raise ValueError('字幕导航新版本必须保留全部旧ASR原始来源，不得删除或改写')
   seen.add(source['file'])
   original=media.safe_path(source['file'],Path(manifest['runDir']))
   if media.sha256(original)!=source['sha256']:raise ValueError('字幕导航旧版本原ASR已改变，不能改SHA继续')
 return media.safe_path(root/('v2-'+v.digest(expected)),Path(manifest['runDir']),exists=False)


def prepare(manifest,episode,documents,check):
 expected=plan(manifest,episode,documents,check)
 # Primary and each reviewer have their own marker; navigation never clears
 # or consumes either active model scope. All extraction here is synchronous.
 media._frame_input(manifest,episode,0)
 directory=version_directory(expected,manifest,episode,check)
 run_root=Path(manifest['runDir'])
 target=media.safe_path(directory/'index.json',run_root,exists=False)
 intent=media.safe_path(directory/'plan.json',run_root,exists=False)
 # Reject every planned derived target before any write or extraction.
 # Existing cache symlinks may not redirect even a partial run outside work.
 for number in range(len(expected['samples'])):
  media.safe_path(directory/f'crop-{number:04d}.png',run_root,exists=False)
 for number in range(math.ceil(len(expected['samples'])/ROWS_PER_PAGE)):
  media.safe_path(directory/f'page-{number:04d}.png',run_root,exists=False)
 for sample in expected['samples']:
  _,_,_,frame_path=media._frame_input(manifest,episode,sample['timeSeconds'])
  media.safe_path(frame_path,run_root,exists=False)
  media.safe_path(frame_path.with_suffix('.json'),run_root,exists=False)
 if intent.exists():
  if json.loads(intent.read_text())!=expected:raise ValueError('字幕导航中断后的原ASR/采样范围改变，不能沿用')
 else:
  check();media.write_json(media.safe_path(intent,run_root,exists=False),expected)
 if target.exists():return validate_index(json.loads(target.read_text()),expected,manifest,episode,check)
 frames=[]
 known={row['timeSeconds']:row for row in media.collect_frames(Path(manifest['runDir']),manifest) if row['episode']==episode}
 for number,sample in enumerate(expected['samples']):
  check();stamp=sample['timeSeconds'];frame=known.get(stamp)
  if frame is None:
   _,_,_,path=media._frame_input(manifest,episode,stamp)
   path=media.safe_path(path,run_root,exists=False)
   if path.exists():
    if path.is_symlink() or path.with_suffix('.json').exists():raise ValueError('字幕导航原帧缓存登记有冲突')
    path.unlink() # Incomplete derived orphan only; source video untouched.
   # Only this server-owned, source-bound plan grants deterministic media
   # preparation. It is not a model tool scope and must not consume or clear
   # either primary/reviewer budget. Arbitrary extract_frame(scope=SCOPE)
   # remains subject to the unchanged real media slot check.
   frame=media.extract_frame(manifest,episode,stamp,check,scope=SCOPE,_budget_reserved=True)
  with Image.open(frame['file']) as native:
   if native.width*native.height>MAX_NATIVE_FRAME_PIXELS:raise ValueError('字幕原帧尺寸超过支持上限，不得缩图')
   box=[0,math.floor(native.height*.72),native.width,native.height]
   crop=native.convert('RGB').crop(box)
  crop_path=media.safe_path(directory/f'crop-{number:04d}.png',run_root,exists=False);_png(crop_path,crop,check,run_root)
  frames.append({'frame':frame,'sourceSegments':sample['sourceSegments'],'cropBox':box,
   'crop':str(crop_path),'cropSha256':media.sha256(crop_path)})
 pages=[]
 for first in range(0,len(frames),ROWS_PER_PAGE):
  items=frames[first:first+ROWS_PER_PAGE]
  crops=[Image.open(row['crop']).convert('RGB') for row in items]
  width=max(c.width for c in crops);height=sum(c.height+LABEL_HEIGHT for c in crops)
  if width*height>MAX_PAGE_PIXELS:raise ValueError('字幕联系图超出native页面上限，不能缩图丢像素')
  page=Image.new('RGB',(width,height),'white');draw=ImageDraw.Draw(page);tiles=[];y=0
  for offset,(row,crop) in enumerate(zip(items,crops)):
   check();page.paste(crop,(0,y));tiles.append({'frameIndex':first+offset,'crop':row['crop'],'xy':[0,y]})
   frame=row['frame'];draw.text((4,y+crop.height),f'EP {episode}  {frame["timeSeconds"]:.3f}s  #{first+offset}',fill='black');y+=crop.height+LABEL_HEIGHT
  path=media.safe_path(directory/f'page-{first//ROWS_PER_PAGE:04d}.png',run_root,exists=False);_png(path,page,check,run_root)
  pages.append({'file':str(path),'sha256':media.sha256(path),'size':list(page.size),'tiles':tiles})
 index={'binding':v.digest(expected),'version':'v2-'+v.digest(expected),'plan':expected,'frames':frames,'pages':pages}
 index['sha256']=v.digest(index);check();media.write_json(media.safe_path(target,run_root,exists=False),index)
 return validate_index(index,expected,manifest,episode,check)


def attachments(index):
 return [page['file'] for page in index['pages']]


def model_index(index):
 """Model-only projection; persisted plans and pixel/source checks stay full.

 All pages and every tile survive in their original order. Real raw frame
 paths/IDs and original ASR segment IDs remain available for factual lookup.
 Cache hashes, stat values and repeated plan metadata are program concerns.
 """
 from compact_evidence import evidence_id
 episode=index['plan']['episode'];frames=index['frames'];pages=[];seen=[]
 for page_number,page in enumerate(index['pages']):
  tiles=[]
  for row_number,tile in enumerate(page['tiles']):
   number=tile['frameIndex']
   if type(number) is not int or not 0<=number<len(frames):raise ValueError('模型导航格编号无效，不能丢格')
   row=frames[number];frame=row['frame'];seen.append(number)
   if frame['episode']!=episode:raise ValueError('模型导航原帧集号不匹配')
   ids=[f"subtitle:{episode}:{source['sourceSha256'][:16]}:{source['segmentIndex']}"
        for source in row['sourceSegments']]
   tiles.append({'row':row_number,'frameIndex':number,'timeSeconds':frame['timeSeconds'],
     'frameId':evidence_id(frame),'fullframe':frame['file'],'cropBox':row['cropBox'],
     'subtitleIds':list(dict.fromkeys(ids))})
  pages.append({'page':page_number,'file':page['file'],'tiles':tiles})
 if seen!=list(range(len(frames))):raise ValueError('模型导航必须完整且按原序保留全部采样格')
 return {'profile':PROFILE,'classification':'derived_navigation','episode':episode,'pages':pages}
