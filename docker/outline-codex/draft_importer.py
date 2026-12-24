"""Import only bound text as unreviewed drafts across an audited runtime change.

This deliberately does not use ordinary previous-run recovery. Old approvals,
model sessions, identity ledgers, reviews and media caches are never returned.
Unknown binding formats are diagnosed and left to normal current generation.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
import re

import media_tools as media
import validation as v
from run_store import TERMINAL

VERSION = "unreviewed-draft-import-v10-r12-seeded-review-text-origin"
R11_IMPORT_VERSION = "unreviewed-draft-import-v9-r11-direct-review-text-origin"
R10_IMPORT_VERSION = "unreviewed-draft-import-v8-r10-body-stage-text-origin"
R9_IMPORT_VERSION = "unreviewed-draft-import-v7-r9-full-review-text-origin"
R8_IMPORT_VERSION = "unreviewed-draft-import-v6-r8-text-origin"
R7_IMPORT_VERSION = "unreviewed-draft-import-v5-r7-domain-text-origin"
R6_IMPORT_VERSION = "unreviewed-draft-import-v4-r6-auto-compact"
# Each admitted runtime has an inspected source manifest and the binding
# algorithm below. Adding another producer requires its own source audit.
V50_SOURCE_RUNTIME = "0519e5fb07a4a5be27010abc7662c2decaed43e89667be91da7a70342089eae8"
V51_SOURCE_RUNTIME = "06133880a63c439f577351f646f62bba229b01ff7e47112a98341e042fbe2ce5"
DESKTOP_RPCFIX_SOURCE_RUNTIME = "653ecacf36fbcf4b1b2aac51ce8b2825cf5c03838cd84c982ff252b868d3741b"
R6_AUTO_COMPACT_SOURCE_RUNTIME = "dce8fa884a1e205519c38b9475384479b16dae2c2034e59c67a28fcf654b6629"
R7_DOMAIN_SOURCE_RUNTIME = "1ee7ee0deb5d564fca9ab9c3b23298dcd95a345d750e08f7d259bbaef3bf356a"
R7_SOURCE_MANIFEST = "9a6974378450fadc8edc2802d86b669a237af15bd66406dd7c874faa465d478a"
R8_SOURCE_RUNTIME = "bf2f4811433b54aa2b1a8fefd27280ef0c93d158e7c387c7d60feffc9b9b28ac"
R8_SOURCE_MANIFEST = "f67d05d341c9127727db2cd4a36b60f09ab327f675239a9cb1fd273d77d6e37b"
R9_SOURCE_RUNTIME = "bfd79bd60ad16c7c584cc0f84f6d0a57c2e0d86c682a7fa9ce1297170e89099e"
R9_SOURCE_MANIFEST = "364afa2ef518079ed7224730ba48a29ab2b1f63b52a0969505032703c3e5a428"
# Exact text-source manifests: R7/R8 domain, R9/R10 full, R11/R12 direct full.
R12_SOURCE_RUNTIME = "b8c88def410ce014598c2136bd221923d6fa744339a589381f7b90f075c964cc"
R12_SOURCE_MANIFEST = "e6848f6476c75a90c291c56f3ab006ec7382940866a80c546a4b8ffb06a54928"
R12_DIRECT_PROFILE = "original-seeded-direct-full-review-v3-bounded-transport"
R11_SOURCE_RUNTIME = "0d9f604446b448943ae80fda47ba9d57e44dd0009510fbe52dfd52bdce900dc8"
R11_SOURCE_MANIFEST = "37252b788512cdad3f2f30f052c7f92fc66eaba3989e0fa14538093b2985d48a"
R10_SOURCE_RUNTIME = "ac791bc86aed03c9b5ec99a14bd72419e8b5167acd27cb45d5f1dd22653b04b1"
R10_SOURCE_MANIFEST = "ab165f313a5d9410d59ab7eb94beaa81b4c34563f1796b6dfeb7edcd1f40c162"
DOMAIN_SOURCE_MANIFESTS = {R7_DOMAIN_SOURCE_RUNTIME: R7_SOURCE_MANIFEST, R8_SOURCE_RUNTIME: R8_SOURCE_MANIFEST, R9_SOURCE_RUNTIME: R9_SOURCE_MANIFEST, R10_SOURCE_RUNTIME: R10_SOURCE_MANIFEST, R11_SOURCE_RUNTIME: R11_SOURCE_MANIFEST, R12_SOURCE_RUNTIME: R12_SOURCE_MANIFEST}
R6_AUTHOR_SESSION = "original-desktop-dense-auto-author"
ORIGIN_PROFILE = "r6-unreviewed-body-origin-v1"
KNOWN_SOURCE_RUNTIMES = frozenset({
    "470d0884f49bd4ae44eba91b4c9b7fc5bf702967384750a98328af818a0bde70",  # v48
    V50_SOURCE_RUNTIME,
    V51_SOURCE_RUNTIME,
    DESKTOP_RPCFIX_SOURCE_RUNTIME,
    R6_AUTO_COMPACT_SOURCE_RUNTIME,
    R7_DOMAIN_SOURCE_RUNTIME,
    R8_SOURCE_RUNTIME,
    R9_SOURCE_RUNTIME,
    R10_SOURCE_RUNTIME,
    R11_SOURCE_RUNTIME,
    R12_SOURCE_RUNTIME,
    "d91e4d257afbedcf95d2d0c52ce2d472df38af6146135dd656081b72a4d93494",
})

# Narrow, audited native producer: R15 text only, never its old fact passes.
R15_NATIVE_SOURCE_RUNTIME = 'd91e4d257afbedcf95d2d0c52ce2d472df38af6146135dd656081b72a4d93494'
R15_NATIVE_SOURCE_MANIFEST = 'cd6eb8e22944b66bf02a9e64c5238a2d404d767cffe56ceee6d259aafa534eaa'
R15_NATIVE_SOURCE_IMAGE = 'sha256:5e4a03c5104291cfca93edc90ddeca894c4146416a90be5dd93577896cdc9aef'
R15_NATIVE_SOURCE_RUN = '90e0c2107a8c11e5f14c928088c6b936'
R15_NATIVE_SOURCE_INPUT = 'f91c8d23d2d39df713a2252a1390cdf73dc38a6b23bfd1999b1e7d0b9e0eb598'
R15_NATIVE_CONTENT_BINDING = 'a16d30130b10ed74f4c521209148f4b8efbb429334fd41bf484a683651600081'
R15_NATIVE_IMPORT_VERSION = 'unreviewed-draft-import-v11-r15-native-direct-text-origin'
R15_NATIVE_PROFILE = 'original-seeded-direct-lean-author-v2'
R15_NATIVE_CAPTURE_SHA = '110111a213b18135bdf7a50d38a650f4d7d5815967e0db4a7986c892f7051ab5'
R15_NATIVE_ACCESS_FIELDS = ('profile', 'transport', 'executionId', 'clientScope', 'status', 'requestHash', 'attemptId', 'httpRequestBodySent')
R15_NATIVE_SESSION_FIELDS = (*R15_NATIVE_ACCESS_FIELDS, 'threadId', 'turnId', 'tools', 'inputImages', 'attachedImages', 'toolActivity', 'result')
R15_NATIVE_CHECKPOINT_SHAS = {'model-e1dd78a808cf874165e23e11416be4d472b68d0802ba2aef8151d4004402e226': '040fe33c76ba87bbabb3a102573a5e8a02a4d09eade1de5cb6107a6574d66ca8', 'pending-body-9690fc5a795cdae5ebe03b2e519a77f65684ec353fa6038b194ce025716ec065': '696e95f8a2bdb2a74fcea6bf6cd5739680d2069f386d73c58193ee03a299eddc', 'direct-author-stage-33600b8467a7581ce23fb2ff7784e1de9070a797471a46f406668d0904ac4b04': 'a1084bb83f572e7d9aa91fe265da76bf890a2ff59da72e4d945ae9420514cde6', 'model-d7b2ac1101d4968651e80f80fde38b107379dc6377370e1faa772d61851c88ad': '90af5ac2f9f5b307cbe9d1c30640fb99c8a1599fc3daf09ae6a041d764c94977', 'decisions-original-responses-a16d30130b10ed74f4c521209148f4b8efbb429334fd41bf484a683651600081': 'c62a637ad9d26a7987cf5df18309c177d3b5d3815794d3fe215c40f8c30b95bf', 'pending-body-8039a510deecad7ed912b91d23ff215e486fb4bf2475573769832381f168f20b': '4630dcd0ae129dd4d0201c668999394447c574ceea3fb0515b7ef206b4c08e60', 'direct-author-stage-d456eb231e186131bb2273b24fe11091be0176e9c63ba73ce1b9ec363701131f': 'a04a2a8964302eab48e9131ac1fec12e3f487ca795a64b388fcd27a36d1c7525'}
R15_NATIVE_FLAGS = {'originalBoundedDirectAuthor': True, 'originalBoundedDirectReview': True, 'originalBoundedParallelAuthor': True, 'originalDesktopDenseAuto': True, 'originalDesktopOCR': False, 'originalDesktopPromptCompact': True, 'originalDomainReviewParallel': False, 'originalDraftAhead': False, 'originalFactDecisions': True, 'originalJointAuthor': False, 'originalLeanAuthorBody': True, 'originalNativeFramePresentation': False, 'originalSubtitleStripNavigation': False}
R15_NATIVE_NOTES = {1: {'count': 13, 'sha256': '4563abf483f16fcdf2deb99aa9b3bd2acd3e6fea05c2f8a51d4980588bccbf49', 'bodySHA256': '8a40cc51bab8a407109e03534897618d20b7f1c0a16adc620363deebad26a41e'}, 2: {'count': 11, 'sha256': '1fb072ee6cec108ba072033c6d8228d88d637b34c56848448aa11913d08760b9', 'bodySHA256': '8bf622c44890504db9fe0eb255d0905d71d98a2ee92536287d32a8c2a1ce229c'}}

# Exact R17 continuation: two nested R15 origins plus one actual native ep4.
R17_NATIVE_SOURCE_RUNTIME = '412c965661c1f0f87a9419d583348259596ebdc6a143603a16b4bbc5342c88eb'
R17_NATIVE_SOURCE_MANIFEST = 'aff0644cbd300783e126999c77b14a0afc39814b35b27585fcd56e672ded96d1'
R17_NATIVE_SOURCE_IMAGE = 'sha256:172722f36f4fa4f6cf2c35e4c22a764b5ada3fef23b66b29cf589fb7a9d46356'
R17_NATIVE_SOURCE_RUN = '566b9926863f031f78bdda34a7a272ad'
R17_NATIVE_SOURCE_INPUT = 'd3d05a31f08a8dfa0e1f957fe6b3cc99b5ae48ec78ae04d2d7a56b03fe767dd3'
R17_NATIVE_CONTENT_BINDING = 'b094aa0ca58a8aec406b682e77f83dd6f8359530dea0bf22522986443b0687f4'
R17_NATIVE_IMPORT_VERSION = 'unreviewed-draft-import-v12-r17-native-and-nested-text-origin'
R17_NATIVE_CAPTURE_SHA = '98d9e95e7405e6289a43caec6836dcb110fa9cf67db704d63c9cb23b6c675525'
R17_NATIVE_PROFILE = R15_NATIVE_PROFILE
R17_NATIVE_FLAGS = R15_NATIVE_FLAGS
R17_NATIVE_ACCESS_FIELDS = R15_NATIVE_ACCESS_FIELDS
R17_NATIVE_SESSION_FIELDS = R15_NATIVE_SESSION_FIELDS
R17_NATIVE_SESSION_SHA = '6a751dc889e5cdaa7393e12ba48a5ec10a8cd928d43321278e45be8cdb7d266a'
R17_NATIVE_CHECKPOINT_SHAS = {'model-ed39609c87f2732dd443f0e16ab9973ff39ba4a26cbfd9e72db2318541d4ee2c': '5f35fbd55bae360e03fee8ea6d4ef40b8515cb5069e101396c90e7dcf8f888ea', 'decisions-original-responses-b094aa0ca58a8aec406b682e77f83dd6f8359530dea0bf22522986443b0687f4': 'f580c7292ac26effa7934a1ead47307b03923a73e0d4f86f4e3f411effd6a3fc', 'imported-body-origin-a6dd91b82ca9961f57cfffce3512df5902f3780cb16e5394e02e9aa238b58e6a': '24b9fe895c4fac03c129bbe431acb8f7b3782eea8f398da805bb9436c8aea27a', 'direct-author-stage-1c7a5e7cde217330c7f3712a670b848dd4c707ca29caa10784eb7333435d9f91': '3ed0d6d7682bd5c118c503b61d139b9cd0fcff846c5ecf55ae96b5cc5a719d89', 'candidate-body-cb9a5d4f196d74e808a09bdd4dc70429dffadc2f25a7f6159e2e93b25fecb2c7': 'b65804adb16c6a2af9219a81be84982bec8018f746d33c757c6c8b93851542a2', 'pending-body-78ff33ea232415f640a59113d39fab647f0c5650cb836c023604dc11bab577ec': 'd528abbcbea6591fac3df67fce3210f16c2e59c6abfd0f6bfed2103ce031c88f', 'direct-author-stage-8d5a1dc573fd30faf7ccc377e3e3e3180dbb37c163ac3c974f63a2a8e9e61939': 'bd35ab99653a9fd46a15dd5654b2f40f8e2e0610d2339cf63e9d49139b2ce5ec', 'imported-body-origin-57b0e8d9f7f85e4c5e9e99f5bcdc37fabb098b5e14c2e0f9c4e10858a36eff95': '916561258c9e0c518adb1519dae11f42eea342db38045fff3b3d11429e4df06f', 'pending-body-a1f7170b22b313aa0741595f676dfd43b4d8d3921df03b981a55ea247a109246': '3cb0e78b403d5a4f10b445de4e3c65156abc2a5853787a9ad0174ff4a21b020f', 'pending-body-cb9a5d4f196d74e808a09bdd4dc70429dffadc2f25a7f6159e2e93b25fecb2c7': '2948bbe0647239a7f75f86040c7a5f6fb4c752ddcf5af4c6b98a0c7d78d39c8e'}
R17_NATIVE_NOTES = {2: {'count': 11, 'sha256': '1fb072ee6cec108ba072033c6d8228d88d637b34c56848448aa11913d08760b9', 'bodySHA256': '8bf622c44890504db9fe0eb255d0905d71d98a2ee92536287d32a8c2a1ce229c'}, 1: {'count': 13, 'sha256': '4563abf483f16fcdf2deb99aa9b3bd2acd3e6fea05c2f8a51d4980588bccbf49', 'bodySHA256': '8a40cc51bab8a407109e03534897618d20b7f1c0a16adc620363deebad26a41e'}, 4: {'count': 10, 'sha256': 'fc264fc71f65751249661a901dfa35b24a1028d3fade52dec6deeaff2cf8055e', 'bodySHA256': '3271fa6708c372ff561da2bdb69c41efc2db8951ca3df5c88dec76ce195a6ddd'}}
KNOWN_SOURCE_RUNTIMES = KNOWN_SOURCE_RUNTIMES | {R17_NATIVE_SOURCE_RUNTIME}


# Exact naturally terminal R18: three nested origins and actual native ep3.
R18_NATIVE_SOURCE_RUNTIME = 'f0e01d1e4305f5f635a7921f286e8b6e9440c91404520dcbedc75ab936d44e31'
R18_NATIVE_SOURCE_MANIFEST = '3d26decb91a36a736dd06a2d3659c33d0e15b6f2d11c9ffe29cbcb307e94beb8'
R18_NATIVE_SOURCE_IMAGE = 'sha256:112b4e0509e88e81fdb046fa020d3a30b8a69f45c74cabf242ba1c27c84529b6'
R18_NATIVE_SOURCE_RUN = 'e87648188354dff61fe887a91e13b3a4'
R18_NATIVE_SOURCE_INPUT = '0a4cccd7eb211685c9c3296a8326a9f9d04b319aafa2401c0324e8dca2ebc4e9'
R18_NATIVE_CONTENT_BINDING = '4d8a5aaef74994e208374d3b3bbc513afd9fab1f4a579a8821c29508e9bd2c80'
R18_NATIVE_IMPORT_VERSION = 'unreviewed-draft-import-v13-r18-four-actual-text-origins'
R18_NATIVE_CAPTURE_SHA = 'a823c2af3f04217572e75ddf077c9cab8da48ca1808c09f8c05ac95db1629503'
R18_NATIVE_SESSION_SHA = '2d250a33c64e3d7a0b28b57fcc4d458e7b0a876e75a9450487d03372c53bc055'
R18_NATIVE_CHECKPOINT_SHAS = {'pending-body-e2846201c7cb796033331a2852c4eb18eacd575a4b39271929a5d2741af0813e': '2c11c2a5f21f496abaa29820255a11a1d680a37f8552d516d295d13bff32bdca', 'model-128b26e31c96389ee31b0e38b665a58fa9036279e71999b04085346635dfc2b2': 'f50e560a5d02473c85532a53654c3110e96cf60302d3197bb42c0c980bcb543d', 'imported-body-origin-89ca8773490246191c8a196e91f1786c119a30dcbe0e353361bbd7dd3b813ea5': '54bc596840f75cb326116a2bbd726523e055ee7accd2799a07353f119b3dad52', 'pending-body-f0da07fff1a397675cdaba2fa14b8470a4586ca880b8a7f4f0fb53c1c7bc0d95': '8e1bfd39485fdf5418c07abfd64d3cc6dcf643fb582b96f3ed158732a2b2a06a', 'decisions-original-responses-4d8a5aaef74994e208374d3b3bbc513afd9fab1f4a579a8821c29508e9bd2c80': 'f61badc740d2102628ec313443a5856962f295492f009fa3562bf4bccfb3cbd3', 'direct-review-stage-e94e19463b7b759c7c7c9a1237808d5be28b4294d8a6c2b5d60f143ccf3a3d2f': '93c2ca43507ad967b4005e1edf4b844ae8c2d29aaf6358272b3dcb753b57779b', 'direct-review-stage-1517f45ab18295ef5c9658a9b2604c8e5503b0584ff4d91f438d3f03f246f8c3': '4554d3b0170bec2d55dd8a641bab00afe42ec34df278078cd24d163b7331992e', 'candidate-body-e68492a100fe2fc3587e6c27052f51202bef69fc4275a43dd84ce4456ddcff69': '9690dbe6d8ae58dca28c3d8de6588f117cf04f83892c9d3be6329219d6b59f7f', 'pending-body-e68492a100fe2fc3587e6c27052f51202bef69fc4275a43dd84ce4456ddcff69': 'aa5f812e8e96c8a418e9939da0c082dc081481f1d2ea7ef10b491045f33243e8', 'imported-body-origin-e61f272e7fbe9388846486bff153d8e519dfc56bc9aa4fe2d2f280257075d6e4': 'a441c318a8fdb9620befd9056491bf4086be65387b4aa1e08f5a28be853120e3', 'model-d7666c8d3d2544adcad6f68b191261e350a3818bec923507fd5aeaad6a2b588b': 'e891a1096bba2915217d08c089b345afc8a5f15e4c15c372b5924a1cc25dcebd', 'direct-review-stage-8e37aef8fe486fd78d1015fd3dbc3fa4ddf7a91695f75ff3917640d32670fd6d': '7107e03f45759819951991c4c5da07df08b70b30f736a906a1647de7ff64942c', 'pending-body-0e5c810e6c09d2bc1c3b512ac3cec8fee4d185bdc26783351c13d895aa5c9752': '226e5dd23fed7cc785464ece222af9897446b680ec774e6b49829e7d93459c84', 'model-c97c5410880b0ada9a66afaab64f133aa3dea58cd14c8a023eafb79515300530': '4080f23e52f6f9a798b6aa7e62eccbfb288dbcd4435b72cc83d93e716c39a042', 'direct-review-stage-7d43d0289e007919e5902faa637d7b7fc812ac9cceeddab488efd3b41d78dd87': '1d6daa3788ca78daaecbf04a715e3d3105a209505c72257f805845dbb96bc748', 'direct-author-stage-dff3e402a1c4802d214d821993ad87d459f4af6032028e08fa71f4f36cdea50e': 'a6da74639b6e59d55102004ab7739edfb4a5ab37dec6fbb1022781f4ef978a56', 'imported-body-origin-879378bf34d7df2a8f3a97ea3b00a5c11b1180f35cd8af1788572c3cb59d8364': '0e78f44b82e0e52e9bdf0499d3cdcbbaee949a709f3a56cc39900dd31498ce59'}
R18_NATIVE_NOTES = {2: {'count': 11, 'sha256': '1fb072ee6cec108ba072033c6d8228d88d637b34c56848448aa11913d08760b9', 'bodySHA256': '8bf622c44890504db9fe0eb255d0905d71d98a2ee92536287d32a8c2a1ce229c'}, 4: {'count': 10, 'sha256': 'fc264fc71f65751249661a901dfa35b24a1028d3fade52dec6deeaff2cf8055e', 'bodySHA256': '3271fa6708c372ff561da2bdb69c41efc2db8951ca3df5c88dec76ce195a6ddd'}, 3: {'count': 11, 'sha256': 'b43d0d664ef52c88e3e180a826a6ea861deab4d14cd71cac1a5e84f6371d9e95', 'bodySHA256': '3da3201da422cba6066e54634bd2b2aef6a1742d20c089348095a42576b4aae8'}, 1: {'count': 13, 'sha256': '4563abf483f16fcdf2deb99aa9b3bd2acd3e6fea05c2f8a51d4980588bccbf49', 'bodySHA256': '8a40cc51bab8a407109e03534897618d20b7f1c0a16adc620363deebad26a41e'}}
R18_NATIVE_PROFILE = R17_NATIVE_PROFILE
R18_NATIVE_FLAGS = R17_NATIVE_FLAGS
R18_NATIVE_ACCESS_FIELDS = R17_NATIVE_ACCESS_FIELDS
R18_NATIVE_SESSION_FIELDS = R17_NATIVE_SESSION_FIELDS
KNOWN_SOURCE_RUNTIMES = KNOWN_SOURCE_RUNTIMES | {R18_NATIVE_SOURCE_RUNTIME}

RESUME_FIELDS = {"resumeFromRunId", "previousInputFingerprint", "mapping"}


class DraftImportRejected(ValueError):
    pass


def _require(condition, message):
    if not condition:
        raise DraftImportRejected(message)


def _plain_path(path: Path, root: Path) -> Path:
    path, root = Path(path), Path(root).resolve()
    if not path.is_absolute():
        path = root / path
    _require(path.is_absolute() and path.is_relative_to(root), "草稿来源路径不属于本任务存储")
    relative = path.relative_to(root)
    current = root
    for part in relative.parts:
        _require(part not in {".", ".."}, "草稿来源路径越界")
        current = current / part
        _require(not current.is_symlink(), "草稿来源或输入不能使用符号链接")
    _require(path.resolve().is_relative_to(root), "草稿来源解析后越界")
    return path


def _json_file(path: Path, root: Path, *, optional=False):
    path = _plain_path(path, root)
    if optional and not path.exists():
        return None, None
    try:
        raw = path.read_bytes()
        value = json.loads(raw)
    except (OSError, ValueError, UnicodeError) as error:
        raise DraftImportRejected("草稿来源文件缺失、损坏或不可读") from error
    return value, hashlib.sha256(raw).hexdigest()


def _request_identity(state, request, run_id):
    _require(isinstance(state, dict) and isinstance(request, dict), "来源状态或请求不是对象")
    for field in ("jobId", "kind", "revision", "inputFingerprint"):
        _require(state.get(field) == request.get(field), "来源状态与请求身份不一致")
    _require(type(request.get("revision")) is int and request["revision"] >= 0, "来源修订号无效")
    _require(state.get("runId") == run_id == v.digest([request['jobId'], request['revision'], request['inputFingerprint']])[:32],
             "来源运行编号与请求身份不一致")
    _require(v.digest(request.get("input")) == request.get("inputFingerprint"), "来源输入指纹无效")
    _require(v.digest({key: value for key, value in request.items() if key != "workerToken"}) == state.get("requestHash"),
             "来源请求摘要无效")
    sources = state.get("runtimeSources")
    _require(isinstance(sources, dict) and sources and all(
        isinstance(name, str) and isinstance(sha, str) and re.fullmatch(r"[a-f0-9]{64}", sha)
        for name, sha in sources.items()), "来源运行时源码清单无效")
    _require(v.digest(sources) == state.get("runtimeFingerprint"), "来源运行时源码摘要无效")


def _base_binding(request, state):
    """Rebuild the audited producer's binding from saved SHA, not current code."""
    sources = state['runtimeSources']
    required = ('workflow.py', 'media_tools.py', 'validation.py', 'prebuilt_evidence.py', 'name_evidence.py')
    # v50 added the proper-name reviewer to content_binding. Do not change
    # v48's historical algorithm or accept arbitrary newer source manifests.
    if state['runtimeFingerprint'] in {V50_SOURCE_RUNTIME, V51_SOURCE_RUNTIME}:
        required += ('proper_name_review.py',)
    if state['runtimeFingerprint'] in {DESKTOP_RPCFIX_SOURCE_RUNTIME, R6_AUTO_COMPACT_SOURCE_RUNTIME, R7_DOMAIN_SOURCE_RUNTIME, R8_SOURCE_RUNTIME, R9_SOURCE_RUNTIME, R10_SOURCE_RUNTIME, R11_SOURCE_RUNTIME, R12_SOURCE_RUNTIME}:
        required += ('note_reconciliation.py', 'proper_name_review.py')
    _require(all(name in sources for name in required), "来源缺少绑定算法所需源码")
    code = {name: sources[name] for name in required}
    for name, sha in sources.items():
        parts = name.split('/')
        if len(parts) == 3 and parts[0] == 'skills' and parts[2] == 'SKILL.md':
            code[parts[1]] = sha
    _require(all(name in code for name in ('video-outline-core', 'video-outline-extract',
                                          'video-outline-replace', 'video-outline-review')), "来源缺少技能摘要")
    task_input = {key: value for key, value in request['input'].items() if key not in RESUME_FIELDS}
    base = v.digest({'input': task_input, 'kind': request['kind'], 'model': request['model'],
                     'effort': request['effort'], 'tolerance': request.get('tolerancePercent', 10),
                     'runtimeFingerprint': state['runtimeFingerprint'], 'code': code})
    if state['runtimeFingerprint'] in {R6_AUTO_COMPACT_SOURCE_RUNTIME, R7_DOMAIN_SOURCE_RUNTIME, R8_SOURCE_RUNTIME, R9_SOURCE_RUNTIME, R10_SOURCE_RUNTIME, R11_SOURCE_RUNTIME, R12_SOURCE_RUNTIME}:
        base = v.digest({'base': base, 'originalDraftAhead': 'single-desktop-author-one-batch-ahead-length-fence-v2'})
    return base


def imported_origin_key(binding, episode):
    return 'imported-body-origin-' + v.digest({'binding': binding, 'episode': episode, 'profile': ORIGIN_PROFILE})


def _compatible_digest(request):
    task_input = {key: value for key, value in request['input'].items() if key not in RESUME_FIELDS}
    return v.digest({'kind': request['kind'], 'input': task_input, 'model': request['model'],
        'effort': request['effort'], 'title': request['title'], 'tolerance': request.get('tolerancePercent', 10),
        'configVersion': request.get('configVersion', 'codex-outline-v1')})


def persist_imported_origin(workflow, item):
    """Keep the unreviewed producer origin separate from all later repairs/passes."""
    provenance = item['provenance']
    if provenance.get('sourceRuntimeFingerprint') not in {R18_NATIVE_SOURCE_RUNTIME, R17_NATIVE_SOURCE_RUNTIME, R15_NATIVE_SOURCE_RUNTIME, R6_AUTO_COMPACT_SOURCE_RUNTIME, R7_DOMAIN_SOURCE_RUNTIME, R8_SOURCE_RUNTIME, R9_SOURCE_RUNTIME, R10_SOURCE_RUNTIME, R11_SOURCE_RUNTIME, R12_SOURCE_RUNTIME}:
        return
    body, author_notes = deepcopy(item['body']), deepcopy(item['authorNotes'])
    origin = {'profile': ORIGIN_PROFILE, 'classification': 'unreviewed_body_origin',
        'binding': workflow.content_binding, 'episode': body['episode'], 'jobId': workflow.request['jobId'],
        'writerSession': f"imported-draft-{body['episode']}", 'body': body, 'authorNotes': author_notes,
        'draftImport': deepcopy(provenance), 'inheritedApprovals': 0}
    origin['sha256'] = v.digest(origin)
    key = imported_origin_key(workflow.content_binding, body['episode'])
    existing = workflow.ctx.load_checkpoint(key)
    _require(existing is None or existing == origin, '当前未审正文来源已经改变，不能覆盖')
    validate_imported_origin(workflow, origin, body, origin['writerSession'], author_notes=author_notes)
    workflow.ctx.checkpoint(key, origin)


def validate_imported_origin(workflow, origin, body, writer_session, *, author_notes=None, repair_sessions=()):
    """Prove text provenance only. Current independent factual gates still own approval."""
    episode = body['episode']
    _require(isinstance(origin, dict) and set(origin) == {'profile', 'classification', 'binding', 'episode',
        'jobId', 'writerSession', 'body', 'authorNotes', 'draftImport', 'inheritedApprovals', 'sha256'},
        '导入正文缺独立来源记录')
    _require(origin['sha256'] == v.digest({k: x for k, x in origin.items() if k != 'sha256'})
        and origin['profile'] == ORIGIN_PROFILE and origin['classification'] == 'unreviewed_body_origin'
        and origin['binding'] == workflow.content_binding and origin['episode'] == episode
        and origin['jobId'] == workflow.request['jobId'] and origin['inheritedApprovals'] == 0
        and writer_session == origin['writerSession'] == f'imported-draft-{episode}',
        '导入正文来源的任务、正文或作者绑定不匹配')
    original = v.body({'kind': 'episode_body', **origin['body'], 'notes': []}, episode)
    _require(original == origin['body'] and not v.length_issues(original, workflow.tolerance),
        '导入来源不是字数合规的原样正文')
    source_notes = origin['authorNotes']
    _require(isinstance(source_notes, list) and all(isinstance(note, str) for note in source_notes),
        '导入来源备注无效')
    p = origin['draftImport']
    _require(isinstance(p, dict) and p.get('version') in {R18_NATIVE_IMPORT_VERSION, R17_NATIVE_IMPORT_VERSION, R15_NATIVE_IMPORT_VERSION, VERSION, R11_IMPORT_VERSION, R10_IMPORT_VERSION, R9_IMPORT_VERSION, R8_IMPORT_VERSION, R7_IMPORT_VERSION, R6_IMPORT_VERSION}
        and p.get('sourceRuntimeFingerprint') in {R18_NATIVE_SOURCE_RUNTIME, R17_NATIVE_SOURCE_RUNTIME, R15_NATIVE_SOURCE_RUNTIME, R6_AUTO_COMPACT_SOURCE_RUNTIME, R7_DOMAIN_SOURCE_RUNTIME, R8_SOURCE_RUNTIME, R9_SOURCE_RUNTIME, R10_SOURCE_RUNTIME, R11_SOURCE_RUNTIME, R12_SOURCE_RUNTIME}
        and p.get('sourceJobId') == workflow.request['jobId']
        and p.get('sourceClassification') in {'pending', 'candidate'}
        and p.get('authorNotesClassification') == 'unverified_source_notes'
        and p.get('importedBodySha256') == v.digest(original)
        and p.get('sourceAuthorNotesSha256') == v.digest(source_notes)
        and p.get('compatibleInputSha256') == _compatible_digest(workflow.request),
        '导入正文原始文字、备注或来源版本不匹配')
    _require(type(p.get('sourceRevision')) is int and 0 <= p['sourceRevision'] < workflow.request['revision']
        and isinstance(p.get('sourceRunId'), str) and re.fullmatch(r'[a-f0-9]{32}', p['sourceRunId'])
        and all(isinstance(p.get(k), str) and re.fullmatch(r'[a-f0-9]{64}', p[k]) for k in
            ('sourceInputFingerprint', 'sourceContentBinding', 'sourceCheckpointSha256', 'sourceBodySha256')),
        '导入正文来源运行或SHA凭据无效')
    task_input = {k: x for k, x in workflow.request['input'].items() if k not in RESUME_FIELDS}
    if p['sourceRuntimeFingerprint'] == R18_NATIVE_SOURCE_RUNTIME:
        _validate_r18_text_proof(workflow, p, original, source_notes)
    elif p['sourceRuntimeFingerprint'] == R17_NATIVE_SOURCE_RUNTIME:
        _validate_r17_text_proof(workflow, p, original, source_notes)
    elif p['sourceRuntimeFingerprint'] == R15_NATIVE_SOURCE_RUNTIME:
        _validate_r15_native_text_proof(workflow, p, original, source_notes)
    elif p['sourceRuntimeFingerprint'] in DOMAIN_SOURCE_MANIFESTS:
        _validate_r7_text_proof(workflow, p, original, source_notes)
    else:
        _require(p['sourceInputFingerprint'] == v.digest(task_input), '导入正文原始输入不匹配')
    _require(p['sourceRunId'] == v.digest([workflow.request['jobId'], p['sourceRevision'], p['sourceInputFingerprint']])[:32],
        '导入正文原始输入或运行身份不匹配')
    suffix = v.digest({'binding': p['sourceContentBinding'], 'episode': episode})
    _require(p.get('sourceCheckpointKey') == ('pending-body-' if p['sourceClassification'] == 'pending'
        else 'candidate-body-') + suffix, '导入正文来源检查点键不匹配')
    if author_notes is not None:
        _require(author_notes == source_notes, '导入正文备注被改写，不能复用来源')
    _require(isinstance(repair_sessions, (list, tuple)) and all(isinstance(s, str) and s.strip() for s in repair_sessions),
        '导入正文修订会话无效')
    if repair_sessions or body != original:
        validate_imported_repairs(workflow, origin, body, repair_sessions)
    return origin


def _r7_run_binding(request, state):
    binding = v.digest({'version': 'codex-outline-v1', 'kind': request['kind'], 'input': request['input'],
        'inputFingerprint': request['inputFingerprint'], 'revision': request['revision'], 'model': request['model'],
        'effort': request['effort'], 'tolerance': request.get('tolerancePercent', 10),
        'stageTimeoutSeconds': request.get('stageTimeoutSeconds', 900), 'title': request['title'],
        'runtimeFingerprint': state['runtimeFingerprint']})
    binding = v.digest({'base': binding, 'originalDraftAhead': 'single-desktop-author-one-batch-ahead-length-fence-v2'})
    if state['runtimeFingerprint'] in {R11_SOURCE_RUNTIME, R12_SOURCE_RUNTIME}:
        binding = v.digest({'base': binding, 'originalBoundedDirectReview': (R12_DIRECT_PROFILE if state['runtimeFingerprint'] == R12_SOURCE_RUNTIME else 'original-bounded-direct-full-review-v1')})
    binding = v.digest({'base': binding, 'originalLeanAuthorBody': 'original-lean-body-author-v1'})
    binding = v.digest({'base': binding, 'originalDesktopDenseAuto': 'original-desktop-dense-auto-v1'})
    binding = v.digest({'base': binding, 'focusedLengthResume': {'profile': 'same-run-lean-length-patch-v1',
        'codeSha256': state['runtimeSources']['focused_length_resume.py']}})
    return v.digest({'base': binding, 'originalDesktopPromptCompact': 'desktop-dense-compact-prompt-v2'})


def _validate_r7_text_proof(workflow, p, body, author_notes):
    proof = p.get('sourceTextProof')
    native = isinstance(proof, dict) and proof.get('classification') == 'foreign_native_candidate_provenance'
    imported_keys = {
        'classification', 'request', 'state', 'origin', 'originCheckpointSha256', 'repairSessions',
        'repairLedger', 'repairLedgerCheckpointSha256', 'repairModels'}
    native_keys = {'classification', 'request', 'state', 'candidate', 'authorAccess'}
    _require(p.get('version') in {VERSION, R11_IMPORT_VERSION, R10_IMPORT_VERSION, R9_IMPORT_VERSION, R8_IMPORT_VERSION, R7_IMPORT_VERSION} and isinstance(proof, dict)
        and set(proof) == (native_keys if native else imported_keys)
        and (native or proof.get('classification') == 'foreign_text_origin_provenance'),
        'Desktop missing isolated text origin proof')
    old, state = proof['request'], proof['state']
    _require(isinstance(old, dict) and 'workerToken' not in old and isinstance(state, dict)
        and set(state) == {'runId', 'jobId', 'kind', 'revision', 'inputFingerprint', 'requestHash',
            'runtimeFingerprint', 'runtimeSources', 'runtimeVersion', 'sourceManifestSHA256'}, 'R7 source identity shape mismatch')
    _request_identity(state, old, p['sourceRunId'])
    _require(state['runtimeFingerprint'] == p['sourceRuntimeFingerprint']
        and state['runtimeFingerprint'] in DOMAIN_SOURCE_MANIFESTS
        and state['sourceManifestSHA256'] == DOMAIN_SOURCE_MANIFESTS[state['runtimeFingerprint']] and state['runtimeVersion'] == 'codex-outline-v1'
        and old['jobId'] == workflow.request['jobId'] == p['sourceJobId']
        and old['revision'] == p['sourceRevision'] and old['inputFingerprint'] == p['sourceInputFingerprint']
        and _compatible_digest(old) == _compatible_digest(workflow.request), 'R7 producer source identity mismatch')
    shim = SimpleNamespace(mapping_comparison=None)
    binding = DraftImporter._binding(shim, old, state, old['input']['expectedEpisodes'], None, (), False)
    _require(binding == p['sourceContentBinding'], 'R7 source content binding mismatch')
    if native:
        _validate_r8_native_candidate(proof, p, body, author_notes, binding)
        return
    origin = proof['origin']
    ancestor = {R7_DOMAIN_SOURCE_RUNTIME: R6_AUTO_COMPACT_SOURCE_RUNTIME,
        R8_SOURCE_RUNTIME: R7_DOMAIN_SOURCE_RUNTIME, R9_SOURCE_RUNTIME: R8_SOURCE_RUNTIME, R10_SOURCE_RUNTIME: R9_SOURCE_RUNTIME, R11_SOURCE_RUNTIME: R10_SOURCE_RUNTIME, R12_SOURCE_RUNTIME: R11_SOURCE_RUNTIME}[state['runtimeFingerprint']]
    _require(isinstance(origin, dict) and origin.get('draftImport', {}).get('sourceRuntimeFingerprint') == ancestor
        and old['input'].get('resumeFromRunId') == origin['draftImport'].get('sourceRunId')
        and old['input'].get('previousInputFingerprint') == origin['draftImport'].get('sourceInputFingerprint')
        and isinstance(proof['originCheckpointSha256'], str)
        and re.fullmatch(r'[a-f0-9]{64}', proof['originCheckpointSha256']), 'Desktop missing exact preceding import chain')
    labels, ledger, models = proof['repairSessions'], proof['repairLedger'], proof['repairModels']
    _require(isinstance(labels, list) and isinstance(models, list), 'R7 source repair provenance malformed')
    if not labels:
        _require(ledger is None and proof['repairLedgerCheckpointSha256'] is None and models == [],
            'R7 unused source repair state cannot be carried')
    else:
        _require(isinstance(ledger, dict) and isinstance(ledger.get('records'), list)
            and len(models) == len(ledger['records']) and len({row['key'] for row in models}) == len(models)
            and isinstance(proof['repairLedgerCheckpointSha256'], str)
            and re.fullmatch(r'[a-f0-9]{64}', proof['repairLedgerCheckpointSha256']), 'R7 source repair model count mismatch')
        for row in models:
            _require(set(row) == {'key', 'model', 'sourceCheckpointSha256', 'session'}
                and {'binding', 'response', 'sha256', 'session'}.issubset(row['model'])
                and set(row['model']).issubset({'binding', 'response', 'sha256', 'session', 'frameUsage'})
                and set(row['session']) == {'status', 'session', 'clientScope', 'threadId', 'turnId', 'requestHash', 'attemptId', 'result'}
                and isinstance(row['sourceCheckpointSha256'], str) and re.fullmatch(r'[a-f0-9]{64}', row['sourceCheckpointSha256']),
                'R7 carried source repair state exceeds text provenance')
    source_checkpoints = {_repair_key(binding, body['episode']): ledger}
    # Keep full checkpoint digests from the historical record while storing
    # only text patch fields. No source model/view checkpoint is rehydrated.
    for row in models:
        record = next(record for record in ledger['records'] if record['modelKey'] == row['key'])
        _require(v.digest(row['model']) == record['modelCheckpointSha256'], 'R7 source repair model projection changed digest')
        source_checkpoints[row['key']] = row['model']
    sessions = {row['model']['session']: row['session'] for row in models}
    source_workflow = SimpleNamespace(request=old, content_binding=binding, binding=_r7_run_binding(old, state),
        tolerance=10, ctx=SimpleNamespace(load_checkpoint=lambda key: source_checkpoints.get(key), session=lambda label: sessions.get(label, {})))
    validate_imported_origin(source_workflow, origin, body, f"imported-draft-{body['episode']}",
        author_notes=author_notes, repair_sessions=labels)


def _validate_r8_native_candidate(proof, p, body, author_notes, binding):
    """Bound text only; foreign author access never becomes current approval."""
    _require(p['sourceRuntimeFingerprint'] == R8_SOURCE_RUNTIME and p['version'] in {VERSION, R11_IMPORT_VERSION, R10_IMPORT_VERSION, R9_IMPORT_VERSION, R8_IMPORT_VERSION},
        'Native text import only supports exact R8 producer')
    candidate, access = proof['candidate'], proof['authorAccess']
    _require(isinstance(candidate, dict) and set(candidate) == {'classification', 'binding', 'writerSession',
        'authorSession', 'jointResponseSha256', 'candidate', 'sha256'}
        and candidate['classification'] == 'unreviewed_body' and candidate['binding'] == binding
        and candidate['writerSession'] == candidate['authorSession'] == R6_AUTHOR_SESSION
        and candidate['sha256'] == v.digest(candidate['candidate']), 'R8 native candidate binding/SHA mismatch')
    raw = candidate['candidate']
    _require(v.body(raw, body['episode']) == body and raw['notes'] == author_notes
        and not v.length_issues(body, 10), 'R8 native body or all source notes changed')
    _require(isinstance(access, dict) and set(access) == {'status', 'session', 'clientScope', 'threadId',
        'turnId', 'requestHash', 'attemptId', 'result'}, 'R8 native author access exceeds text provenance')
    _repair_access(access, R6_AUTHOR_SESSION)
    response = access['result']; v.conform(response, v.schema('body_batch'))
    _require(v.digest(response) == candidate['jointResponseSha256'], 'R8 candidate differs from completed author result')
    rows = response['episodes']
    _require(len({row['episode'] for row in rows}) == len(rows)
        and all(row['episode'] in proof['request']['input']['expectedEpisodes'] for row in rows)
        and [row for row in rows if row['episode'] == body['episode']] == [raw],
        'R8 candidate text/notes are not exact authored episode')


def _repair_key(binding, episode):
    return 'imported-body-repairs-' + v.digest({'binding': binding, 'episode': episode, 'profile': ORIGIN_PROFILE})


def _repair_access(state, label):
    _require(isinstance(state, dict) and state.get('status') == 'completed'
        and state.get('session', label) == label and all(isinstance(state.get(k), str) and state[k] for k in
            ('clientScope', 'threadId', 'turnId', 'requestHash', 'attemptId')), '导入稿修订缺真实已完成模型会话')
    return {k: state[k] for k in ('clientScope', 'threadId', 'turnId', 'requestHash', 'attemptId')}


def validate_imported_repairs(workflow, origin, body, repair_sessions):
    ledger = workflow.ctx.load_checkpoint(_repair_key(workflow.content_binding, body['episode']))
    _require(isinstance(ledger, dict) and set(ledger) == {'profile', 'binding', 'originSha256', 'records', 'sha256'}
        and ledger['profile'] == ORIGIN_PROFILE and ledger['binding'] == workflow.content_binding
        and ledger['originSha256'] == origin['sha256'] and isinstance(ledger['records'], list)
        and ledger['sha256'] == v.digest({k: x for k, x in ledger.items() if k != 'sha256'}),
        '导入稿修订缺当前版本完整模型链')
    current = origin['body']
    labels = []
    for record in ledger['records']:
        _require(set(record) == {'beforeSha256', 'after', 'afterSha256', 'label', 'modelKey', 'modelCheckpointSha256',
            'wireSha256', 'access', 'sha256'} and record['sha256'] == v.digest({k: x for k, x in record.items() if k != 'sha256'})
            and record['beforeSha256'] == v.digest(current) and record['afterSha256'] == v.digest(record['after']),
            '导入稿修订链的起点或正文SHA不一致')
        model = workflow.ctx.load_checkpoint(record['modelKey'])
        state = workflow.ctx.session(record['label'])
        _require(isinstance(model, dict) and model.get('binding') == workflow.binding
            and model.get('session') == record['label'] and model.get('sha256') == v.digest(model.get('response'))
            and record['modelCheckpointSha256'] == v.digest(model) and record['wireSha256'] == model['sha256']
            and _repair_access(state, record['label']) == record['access']
            and v.digest(state.get('result')) == record['wireSha256'], '导入稿修订raw或真实会话归属不一致')
        wire = model['response']; v.conform(wire, v.schema('body_patch'))
        updated = {**current, **{p['field']: p['value'].strip() for p in wire['patches']}}
        _require(updated == record['after'], '导入稿正文不是已记录模型补丁的原样合并')
        current = updated; labels.append(record['label'])
    _require(labels == list(repair_sessions) and current == body, '导入稿当前正文或修订会话未完整绑定模型链')
    return ledger


def persist_imported_repair(workflow, current, updated, label, wire, model_key):
    origin = workflow.ctx.load_checkpoint(imported_origin_key(workflow.content_binding, current['episode']))
    if origin is None:
        return
    model = workflow.ctx.load_checkpoint(model_key)
    state = workflow.ctx.session(label)
    _require(isinstance(model, dict) and model.get('binding') == workflow.binding and model.get('session') == label
        and model.get('sha256') == v.digest(wire) and model.get('response') == wire
        and v.digest(state.get('result')) == v.digest(wire), '导入稿修订未绑定正常模型检查点')
    record = {'beforeSha256': v.digest(current), 'after': deepcopy(updated), 'afterSha256': v.digest(updated),
        'label': label, 'modelKey': model_key, 'modelCheckpointSha256': v.digest(model),
        'wireSha256': v.digest(wire), 'access': _repair_access(state, label)}
    record['sha256'] = v.digest(record)
    key = _repair_key(workflow.content_binding, current['episode'])
    with workflow._workflow_lock:
        ledger = workflow.ctx.load_checkpoint(key)
        if ledger is None:
            ledger = {'profile': ORIGIN_PROFILE, 'binding': workflow.content_binding, 'originSha256': origin['sha256'],
                'records': [], 'sha256': ''}
        elif ledger.get('records') and ledger['records'][-1] == record:
            validate_imported_repairs(workflow, origin, updated, [r['label'] for r in ledger['records']])
            return
        else:
            validate_imported_repairs(workflow, origin, current, [r['label'] for r in ledger['records']])
        _require((ledger['records'][-1]['afterSha256'] if ledger['records'] else v.digest(origin['body'])) == v.digest(current),
            '导入稿修订不能跳过已有起点')
        ledger['records'].append(record)
        ledger['sha256'] = v.digest({k: x for k, x in ledger.items() if k != 'sha256'})
        workflow.ctx.checkpoint(key, ledger)


def require_imported_writer(workflow, body, writer_session, *, author_notes=None, repair_sessions=()):
    key = imported_origin_key(workflow.content_binding, body['episode'])
    origin = workflow.ctx.load_checkpoint(key)
    if origin is None and callable(getattr(workflow.ctx, 'load_previous_checkpoint', None)):
        origin = workflow.ctx.load_previous_checkpoint(key)
    validate_imported_origin(workflow, origin, body, writer_session,
        author_notes=author_notes, repair_sessions=repair_sessions)
    # Same-runtime recovery may copy the proven origin; cross-runtime generic
    # previous checkpoints are never available from WorkflowContext.
    workflow.ctx.checkpoint(key, origin)
    return origin


def imported_approval_origin(workflow, body, writer_session, author_notes, repair_sessions):
    """Carry the actual import/repair writer through the ordinary corebody path."""
    origin = workflow.ctx.load_checkpoint(imported_origin_key(workflow.content_binding, body['episode']))
    if origin is None:
        return writer_session, repair_sessions
    _require(writer_session in {origin['writerSession'], getattr(workflow, 'AUTHOR_SESSION', None)},
        '导入稿当前作者标签不属于已证实的来源')
    ledger = workflow.ctx.load_checkpoint(_repair_key(workflow.content_binding, body['episode']))
    actual = [row['label'] for row in ledger['records']] if isinstance(ledger, dict) else []
    proposed = list(repair_sessions)
    _require(proposed == actual or proposed and actual[-len(proposed):] == proposed,
        '导入稿修订会话必须来自实际完整模型链')
    validate_imported_origin(workflow, origin, body, origin['writerSession'],
        author_notes=author_notes, repair_sessions=actual)
    return origin['writerSession'], actual


def _canonical_mapping(mapping):
    """Ignore JSON/key and row order only; retain every field and every note."""
    result = deepcopy(mapping)
    result['rows'] = sorted(result['rows'], key=lambda row: (row['sheetName'], row['rowNumber']))
    for row in result['rows']:
        row['episodes'] = sorted(row['episodes'])
    return result


def _mapping_structure(mapping):
    """Eligibility for text re-review, never semantic equivalence or approval.

    Both mappings must first pass v.mapping against all unchanged source rows.
    Explanations are model output, not additional replacement instructions; the
    current reviewer reads the original cells and the freshly derived rules.
    Keep both explanations separately in the import diagnostic for audit.
    """
    canonical = _canonical_mapping(mapping)
    return {'kind': canonical['kind'], 'rows': [
        {key: row[key] for key in ('sheetName', 'rowNumber', 'type', 'confidence', 'episodes')}
        for row in canonical['rows']]}


def _r15_native_binding(request, state):
    """Rebuild this inspected no-DraftAhead/parallel/direct producer exactly."""
    _require(state['runtimeFingerprint'] == R15_NATIVE_SOURCE_RUNTIME
        and state.get('sourceManifestSHA256') == R15_NATIVE_SOURCE_MANIFEST
        and request['revision'] == 15 and request['inputFingerprint'] == R15_NATIVE_SOURCE_INPUT
        and {k: x for k, x in request.items() if k.startswith('original')} == R15_NATIVE_FLAGS,
        'R15 exact source runtime/manifest/request/flags changed')
    sources = state['runtimeSources']
    code = {name: sources[name] for name in ('workflow.py', 'note_reconciliation.py', 'media_tools.py',
        'validation.py', 'prebuilt_evidence.py', 'name_evidence.py', 'proper_name_review.py')}
    for name, sha in sources.items():
        parts = name.split('/')
        if len(parts) == 3 and parts[0] == 'skills' and parts[2] == 'SKILL.md':
            code[parts[1]] = sha
    task_input = {k: x for k, x in request['input'].items() if k not in RESUME_FIELDS}
    binding = v.digest({'input': task_input, 'kind': request['kind'], 'model': request['model'],
        'effort': request['effort'], 'tolerance': request.get('tolerancePercent', 10),
        'runtimeFingerprint': state['runtimeFingerprint'], 'code': code})
    binding = v.digest({'base': binding, 'originalBoundedParallelAuthor': 'two-singleton-direct-authors-bounded-ready-v1'})
    binding = v.digest({'base': binding, 'authorCodeSha256': sources['autonomous_workflow.py'],
        'runtimeFingerprint': state['runtimeFingerprint']})
    for field, profile in (('originalBoundedDirectReview', 'original-seeded-direct-full-review-v3-bounded-transport'),
        ('authorProtocol', 'original-entity-subject-decisions-v2-r2'), ('originalLeanAuthorBody', 'original-lean-body-author-v1'),
        ('originalBoundedDirectAuthor', R15_NATIVE_PROFILE), ('originalDesktopDenseAuto', 'original-desktop-dense-auto-v1')):
        binding = v.digest({'base': binding, field: profile})
    binding = v.digest({'base': binding, 'focusedLengthResume': {'profile': 'same-run-lean-length-patch-v1',
        'codeSha256': sources['focused_length_resume.py']}})
    binding = v.digest({'base': binding, 'originalDesktopPromptCompact': 'desktop-dense-compact-prompt-v2'})
    _require(binding == R15_NATIVE_CONTENT_BINDING, 'R15 producer content binding differs from actual audited source')
    return binding


def _r15_native_run_binding(request, state):
    binding = v.digest({'version': 'codex-outline-v1', 'kind': request['kind'], 'input': request['input'],
        'inputFingerprint': request['inputFingerprint'], 'revision': request['revision'], 'model': request['model'],
        'effort': request['effort'], 'tolerance': request.get('tolerancePercent', 10),
        'stageTimeoutSeconds': request.get('stageTimeoutSeconds', 900), 'title': request['title'],
        'runtimeFingerprint': state['runtimeFingerprint']})
    for field, profile in (('originalBoundedParallelAuthor', 'two-singleton-direct-authors-bounded-ready-v1'),
        ('originalBoundedDirectReview', 'original-seeded-direct-full-review-v3-bounded-transport'),
        ('originalLeanAuthorBody', 'original-lean-body-author-v1'), ('originalBoundedDirectAuthor', R15_NATIVE_PROFILE),
        ('originalDesktopDenseAuto', 'original-desktop-dense-auto-v1')):
        binding = v.digest({'base': binding, field: profile})
    binding = v.digest({'base': binding, 'focusedLengthResume': {'profile': 'same-run-lean-length-patch-v1',
        'codeSha256': state['runtimeSources']['focused_length_resume.py']}})
    return v.digest({'base': binding, 'originalDesktopPromptCompact': 'desktop-dense-compact-prompt-v2'})


def _r15_native_checkpoint(row):
    _require(isinstance(row, dict) and set(row) == {'key', 'fileSHA256', 'value'}, 'R15 whole checkpoint proof missing')
    encoded = json.dumps({'key': row['key'], 'value': row['value']}, ensure_ascii=False, sort_keys=True).encode()
    _require(R15_NATIVE_CHECKPOINT_SHAS.get(row['key']) == row['fileSHA256'] == hashlib.sha256(encoded).hexdigest(),
        'R15 source checkpoint differs from exact actual atomic JSON bytes')
    return row['value']


def _validate_r15_native_text_proof(workflow, p, body, author_notes):
    proof = p.get('sourceTextProof'); episode = body['episode']
    _require(episode in R15_NATIVE_NOTES and p['version'] == R15_NATIVE_IMPORT_VERSION
        and p['sourceRunId'] == R15_NATIVE_SOURCE_RUN and p['sourceRevision'] == 15
        and p['sourceInputFingerprint'] == R15_NATIVE_SOURCE_INPUT
        and p['sourceRuntimeFingerprint'] == R15_NATIVE_SOURCE_RUNTIME and p['sourceClassification'] == 'pending',
        'Only actual two R15 native unreviewed pending bodies may import')
    _require(isinstance(proof, dict) and set(proof) == {'classification', 'sourceImageId', 'sourceCaptureSHA256',
        'request', 'state', 'pending', 'journal', 'stage', 'model', 'authorAccess'}
        and proof['classification'] == 'foreign_r15_native_direct_pending_text_provenance'
        and proof['sourceImageId'] == R15_NATIVE_SOURCE_IMAGE and proof['sourceCaptureSHA256'] == R15_NATIVE_CAPTURE_SHA,
        'R15 native producer provenance shape/image/capture changed')
    old, state = proof['request'], proof['state']
    state_fields = {'runId', 'jobId', 'kind', 'revision', 'inputFingerprint', 'requestHash', 'runtimeVersion',
        'runtimeFingerprint', 'runtimeSources', 'sourceManifestSHA256', 'status', 'quiescent', 'process',
        'processes', 'executionId', 'modelCalls'}
    _require(isinstance(old, dict) and 'workerToken' not in old and isinstance(state, dict)
        and set(state) == state_fields, 'R15 text proof contains unsupported state or private request fields')
    _request_identity(state, old, R15_NATIVE_SOURCE_RUN)
    _require(state['status'] == 'needs_review' and state['quiescent'] is True
        and not state['process'] and not state['processes'] and state['modelCalls'] == 6
        and state['runtimeVersion'] == 'codex-outline-v1' and old['kind'] == 'original'
        and old['jobId'] == workflow.request['jobId'] == p['sourceJobId']
        and _compatible_digest(old) == _compatible_digest(workflow.request)
        and {k: x for k, x in workflow.request.items() if k.startswith('original')} == R15_NATIVE_FLAGS,
        'R15 producer terminal identity or current original source settings changed')
    binding = _r15_native_binding(old, state)
    _require(binding == p['sourceContentBinding'], 'R15 text content binding changed')
    pending, journal, stage, model = (_r15_native_checkpoint(proof[name]) for name in ('pending', 'journal', 'stage', 'model'))
    suffix = v.digest({'binding': binding, 'episode': episode}); expected = R15_NATIVE_NOTES[episode]
    _require(proof['pending']['key'] == p['sourceCheckpointKey'] == 'pending-body-' + suffix
        and proof['pending']['fileSHA256'] == p['sourceCheckpointSha256']
        and set(pending) == {'binding', 'pending', 'body', 'writerSession', 'authorNotes', 'issues', 'feedback', 'repairSessions', 'sha256'}
        and pending['binding'] == binding and pending['pending'] is True
        and pending['writerSession'] == R6_AUTHOR_SESSION and pending['issues'] == pending['feedback'] == pending['repairSessions'] == []
        and pending['sha256'] == v.digest({k: x for k, x in pending.items() if k != 'sha256'})
        and pending['body'] == body and pending['authorNotes'] == author_notes
        and len(author_notes) == expected['count'] and v.digest(author_notes) == expected['sha256']
        and v.digest(body) == expected['bodySHA256'] == p['sourceBodySha256'],
        'R15 pending whole body/ordered notes/unchecked status changed')
    stage_binding = {'profile': R15_NATIVE_PROFILE, 'runId': state['runId'], 'executionId': state['executionId'],
        'binding': binding, 'jobId': old['jobId'], 'inputFingerprint': old['inputFingerprint'],
        'runtimeFingerprint': state['runtimeFingerprint'], 'model': old['model'], 'effort': old['effort'],
        'episodes': [episode], 'templateSha256': old['input']['template']['sha256']}
    _require(proof['stage']['key'] == 'direct-author-stage-' + v.digest(stage_binding)
        and all(stage.get(k) == x for k, x in stage_binding.items())
        and stage['sha256'] == v.digest({k: x for k, x in stage.items() if k != 'sha256'})
        and stage.get('classification') == 'unreviewed_author_source_transport'
        and stage.get('status') == 'completed_unreviewed' and stage.get('quiescent') is True
        and stage.get('factPass') is False and stage.get('tools') == stage.get('newFramesUsed') == 0,
        'R15 source direct stage is not the exact stopped unreviewed source request')
    _require(proof['journal']['key'] == stage['authorJournalKey'] == 'decisions-original-responses-' + binding
        and journal['binding'] == binding and journal['sha256'] == v.digest({k: x for k, x in journal.items() if k != 'sha256'}),
        'R15 native journal binding or whole source digest changed')
    rows = [row for row in journal['records'] if row['episodes'] == [episode]]
    _require(len(rows) == 1, 'R15 native raw author record is ambiguous or missing')
    raw = rows[0]
    _require(raw['sha256'] == v.digest({k: x for k, x in raw.items() if k != 'sha256'})
        and raw['state'] == 'validated_unreviewed_batch' and raw['invalidatedEpisodes'] == []
        and raw['protocolVersion'] == 'original-lean-body-author-v1'
        and raw['binding'] == binding and raw['runtimeFingerprint'] == state['runtimeFingerprint']
        and raw['jobId'] == old['jobId'] and raw['inputFingerprint'] == old['inputFingerprint']
        and raw['templateSha256'] == old['input']['template']['sha256']
        and len(raw['videos']) == 1 and set(raw['videos'][0]) == {'episode', 'sha256', 'durationSeconds'}
        and raw['videos'][0]['episode'] == episode
        and raw['videos'][0]['sha256'] == next(row['sha256'] for row in old['input']['videos'] if row['episode'] == episode)
        and type(raw['videos'][0]['durationSeconds']) in {int, float} and raw['videos'][0]['durationSeconds'] > 0
        and raw['rawSha256'] == stage['authorRawSha256'] == v.digest(raw['response']),
        'R15 lean raw is not bound to the actual original video/template')
    v.conform(raw['response'], v.schema('body_batch'))
    _require([row['episode'] for row in raw['response']['episodes']] == [episode], 'R15 raw body episode changed')
    raw_body = raw['response']['episodes'][0]
    _require(v.body(raw_body, episode) == body and raw_body['notes'] == author_notes,
        'R15 pending prose/ordered notes are not original model raw')
    envelope = stage['authorHTTPResponse']
    _require(stage['authorResponsePointer'] == '/bodyBatch' and envelope['status'] == 'body'
        and envelope['bodyBatch'] == raw['response'] and envelope['needsFrameIds'] == envelope['missingFields'] == envelope['episodeNotes'] == []
        and stage['authorHTTPResponseSha256'] == v.digest(envelope)
        and model['binding'] == _r15_native_run_binding(old, state) and model['session'] == stage['authorSession']
        and model['response'] == envelope and model['sha256'] == v.digest(envelope) and model['frameUsage'] == 0,
        'R15 body is not the real completed whole HTTP/model checkpoint response')
    access = proof['authorAccess']; session = stage['authorSession']
    _require(isinstance(access, dict) and set(access) == set(R15_NATIVE_SESSION_FIELDS)
        and stage['authorAccess'] == {name: access.get(name) for name in R15_NATIVE_ACCESS_FIELDS}
        and access['status'] == 'completed' and access['transport'] == 'responses-direct'
        and access['profile'] == R15_NATIVE_PROFILE and access['executionId'] == state['executionId']
        and access['requestHash'] and access['attemptId'] and access['httpRequestBodySent'] is True
        and access['threadId'] is None and access['turnId'] is None and access['tools'] == 0
        and access['result'] == envelope and session != R6_AUTHOR_SESSION,
        'R15 source author must be its physical completed direct session, never the legacy writer alias')
    frames = stage['attachedFrames']; image_fields = ('id', 'episode', 'timeSeconds', 'videoSha256')
    attached = [{**{key: row[key] for key in image_fields}, 'path': row['file'], 'sha256': row['sha256']} for row in frames]
    _require(len(frames) == access['inputImages'] == len(access['attachedImages']) == 64
        and [{key: row.get(key) for key in attached[index]} for index, row in enumerate(access['attachedImages'])] == attached
        and all(row.get('type') == 'directInputImage' and row.get('status') == 'request_body_sent' for row in access['toolActivity'])
        and all(row['episode'] == episode and row['videoSha256'] == raw['videos'][0]['sha256'] for row in frames),
        'R15 source actual original PNG supply receipt changed')
    _require(not v.length_issues(body, 10), 'R15 source body no longer meets unchanged template lengths')
    return proof


def _r17_native_binding(request, state):
    """Rebuild this inspected no-DraftAhead/parallel/direct producer exactly."""
    _require(state['runtimeFingerprint'] == R17_NATIVE_SOURCE_RUNTIME
        and state.get('sourceManifestSHA256') == R17_NATIVE_SOURCE_MANIFEST
        and request['revision'] == 17 and request['inputFingerprint'] == R17_NATIVE_SOURCE_INPUT
        and {k: x for k, x in request.items() if k.startswith('original')} == R17_NATIVE_FLAGS,
        'R17 exact source runtime/manifest/request/flags changed')
    sources = state['runtimeSources']
    code = {name: sources[name] for name in ('workflow.py', 'note_reconciliation.py', 'media_tools.py',
        'validation.py', 'prebuilt_evidence.py', 'name_evidence.py', 'proper_name_review.py')}
    for name, sha in sources.items():
        parts = name.split('/')
        if len(parts) == 3 and parts[0] == 'skills' and parts[2] == 'SKILL.md':
            code[parts[1]] = sha
    task_input = {k: x for k, x in request['input'].items() if k not in RESUME_FIELDS}
    binding = v.digest({'input': task_input, 'kind': request['kind'], 'model': request['model'],
        'effort': request['effort'], 'tolerance': request.get('tolerancePercent', 10),
        'runtimeFingerprint': state['runtimeFingerprint'], 'code': code})
    binding = v.digest({'base': binding, 'originalBoundedParallelAuthor': 'two-singleton-direct-authors-bounded-ready-v1'})
    binding = v.digest({'base': binding, 'authorCodeSha256': sources['autonomous_workflow.py'],
        'runtimeFingerprint': state['runtimeFingerprint']})
    for field, profile in (('originalBoundedDirectReview', 'original-seeded-direct-full-review-v3-bounded-transport'),
        ('authorProtocol', 'original-entity-subject-decisions-v2-r2'), ('originalLeanAuthorBody', 'original-lean-body-author-v1'),
        ('originalBoundedDirectAuthor', R17_NATIVE_PROFILE), ('originalDesktopDenseAuto', 'original-desktop-dense-auto-v1')):
        binding = v.digest({'base': binding, field: profile})
    binding = v.digest({'base': binding, 'focusedLengthResume': {'profile': 'same-run-lean-length-patch-v1',
        'codeSha256': sources['focused_length_resume.py']}})
    binding = v.digest({'base': binding, 'originalDesktopPromptCompact': 'desktop-dense-compact-prompt-v2'})
    _require(binding == R17_NATIVE_CONTENT_BINDING, 'R17 producer content binding differs from actual audited source')
    return binding


def _r17_native_checkpoint(row):
    _require(isinstance(row, dict) and set(row) == {'key', 'fileSHA256', 'value'}, 'R17 whole checkpoint proof missing')
    encoded = json.dumps({'key': row['key'], 'value': row['value']}, ensure_ascii=False, sort_keys=True).encode()
    _require(R17_NATIVE_CHECKPOINT_SHAS.get(row['key']) == row['fileSHA256'] == hashlib.sha256(encoded).hexdigest(),
        'R17 source checkpoint differs from exact actual atomic JSON bytes')
    return row['value']


def _validate_r17_native_text_proof(workflow, p, body, author_notes):
    proof = p.get('sourceTextProof'); episode = body['episode']
    _require(episode == 4 and p['version'] == R17_NATIVE_IMPORT_VERSION
        and p['sourceRunId'] == R17_NATIVE_SOURCE_RUN and p['sourceRevision'] == 17
        and p['sourceInputFingerprint'] == R17_NATIVE_SOURCE_INPUT
        and p['sourceRuntimeFingerprint'] == R17_NATIVE_SOURCE_RUNTIME and p['sourceClassification'] == 'pending',
        'Only the actual R17 episode 4 native unreviewed pending body may import')
    _require(isinstance(proof, dict) and set(proof) == {'classification', 'sourceImageId', 'sourceCaptureSHA256',
        'request', 'state', 'pending', 'journal', 'stage', 'model', 'candidate', 'authorAccess'}
        and proof['classification'] == 'foreign_r17_native_direct_pending_text_provenance'
        and proof['sourceImageId'] == R17_NATIVE_SOURCE_IMAGE and proof['sourceCaptureSHA256'] == R17_NATIVE_CAPTURE_SHA,
        'R17 native producer provenance shape/image/capture changed')
    old, state = proof['request'], proof['state']
    state_fields = {'runId', 'jobId', 'kind', 'revision', 'inputFingerprint', 'requestHash', 'runtimeVersion',
        'runtimeFingerprint', 'runtimeSources', 'sourceManifestSHA256', 'status', 'quiescent', 'process',
        'processes', 'executionId', 'modelCalls'}
    _require(isinstance(old, dict) and 'workerToken' not in old and isinstance(state, dict)
        and set(state) == state_fields, 'R17 text proof contains unsupported state or private request fields')
    _request_identity(state, old, R17_NATIVE_SOURCE_RUN)
    _require(state['status'] in {'needs_review', 'stopped'} and state['quiescent'] is True
        and not state['process'] and not state['processes'] and state['modelCalls'] == 5
        and state['runtimeVersion'] == 'codex-outline-v1' and old['kind'] == 'original'
        and old['jobId'] == workflow.request['jobId'] == p['sourceJobId']
        and _compatible_digest(old) == _compatible_digest(workflow.request)
        and {k: x for k, x in workflow.request.items() if k.startswith('original')} == R17_NATIVE_FLAGS,
        'R17 producer terminal identity or current original source settings changed')
    binding = _r17_native_binding(old, state)
    _require(binding == p['sourceContentBinding'], 'R17 text content binding changed')
    pending, journal, stage, model = (_r17_native_checkpoint(proof[name]) for name in ('pending', 'journal', 'stage', 'model'))
    suffix = v.digest({'binding': binding, 'episode': episode}); expected = R17_NATIVE_NOTES[episode]
    _require(proof['pending']['key'] == p['sourceCheckpointKey'] == 'pending-body-' + suffix
        and proof['pending']['fileSHA256'] == p['sourceCheckpointSha256']
        and set(pending) == {'binding', 'pending', 'body', 'writerSession', 'authorNotes', 'issues', 'feedback', 'repairSessions', 'sha256'}
        and pending['binding'] == binding and pending['pending'] is True
        and pending['writerSession'] == R6_AUTHOR_SESSION and pending['issues'] == pending['feedback'] == pending['repairSessions'] == []
        and pending['sha256'] == v.digest({k: x for k, x in pending.items() if k != 'sha256'})
        and pending['body'] == body and pending['authorNotes'] == author_notes
        and len(author_notes) == expected['count'] and v.digest(author_notes) == expected['sha256']
        and v.digest(body) == expected['bodySHA256'] == p['sourceBodySha256'],
        'R17 pending whole body/ordered notes/unchecked status changed')
    stage_binding = {'profile': R17_NATIVE_PROFILE, 'runId': state['runId'], 'executionId': state['executionId'],
        'binding': binding, 'jobId': old['jobId'], 'inputFingerprint': old['inputFingerprint'],
        'runtimeFingerprint': state['runtimeFingerprint'], 'model': old['model'], 'effort': old['effort'],
        'episodes': [episode], 'templateSha256': old['input']['template']['sha256']}
    _require(proof['stage']['key'] == 'direct-author-stage-' + v.digest(stage_binding)
        and all(stage.get(k) == x for k, x in stage_binding.items())
        and stage['sha256'] == v.digest({k: x for k, x in stage.items() if k != 'sha256'})
        and stage.get('classification') == 'unreviewed_author_source_transport'
        and stage.get('status') == 'completed_unreviewed' and stage.get('quiescent') is True
        and stage.get('factPass') is False and stage.get('tools') == stage.get('newFramesUsed') == 0,
        'R17 source direct stage is not the exact stopped unreviewed source request')
    _require(proof['journal']['key'] == stage['authorJournalKey'] == 'decisions-original-responses-' + binding
        and journal['binding'] == binding and journal['sha256'] == v.digest({k: x for k, x in journal.items() if k != 'sha256'}),
        'R17 native journal binding or whole source digest changed')
    rows = [row for row in journal['records'] if row['episodes'] == [episode]]
    _require(len(rows) == 1, 'R17 native raw author record is ambiguous or missing')
    raw = rows[0]
    _require(raw['sha256'] == v.digest({k: x for k, x in raw.items() if k != 'sha256'})
        and raw['state'] == 'validated_unreviewed_batch' and raw['invalidatedEpisodes'] == []
        and raw['protocolVersion'] == 'original-lean-body-author-v1'
        and raw['binding'] == binding and raw['runtimeFingerprint'] == state['runtimeFingerprint']
        and raw['jobId'] == old['jobId'] and raw['inputFingerprint'] == old['inputFingerprint']
        and raw['templateSha256'] == old['input']['template']['sha256']
        and len(raw['videos']) == 1 and set(raw['videos'][0]) == {'episode', 'sha256', 'durationSeconds'}
        and raw['videos'][0]['episode'] == episode
        and raw['videos'][0]['sha256'] == next(row['sha256'] for row in old['input']['videos'] if row['episode'] == episode)
        and type(raw['videos'][0]['durationSeconds']) in {int, float} and raw['videos'][0]['durationSeconds'] > 0
        and raw['rawSha256'] == stage['authorRawSha256'] == v.digest(raw['response']),
        'R17 lean raw is not bound to the actual original video/template')
    v.conform(raw['response'], v.schema('body_batch'))
    _require([row['episode'] for row in raw['response']['episodes']] == [episode], 'R17 raw body episode changed')
    raw_body = raw['response']['episodes'][0]
    _require(v.body(raw_body, episode) == body and raw_body['notes'] == author_notes,
        'R17 pending prose/ordered notes are not original model raw')
    envelope = stage['authorHTTPResponse']
    _require(stage['authorResponsePointer'] == '/bodyBatch' and envelope['status'] == 'body'
        and envelope['bodyBatch'] == raw['response'] and envelope['needsFrameIds'] == envelope['missingFields'] == envelope['episodeNotes'] == []
        and stage['authorHTTPResponseSha256'] == v.digest(envelope)
        and model['binding'] == _r15_native_run_binding(old, state) and model['session'] == stage['authorSession']
        and model['response'] == envelope and model['sha256'] == v.digest(envelope) and model['frameUsage'] == 0,
        'R17 body is not the real completed whole HTTP/model checkpoint response')
    access = proof['authorAccess']; session = stage['authorSession']
    _require(isinstance(access, dict) and set(access) == set(R17_NATIVE_SESSION_FIELDS)
        and v.digest(access) == R17_NATIVE_SESSION_SHA
        and stage['authorAccess'] == {name: access.get(name) for name in R17_NATIVE_ACCESS_FIELDS}
        and access['status'] == 'completed' and access['transport'] == 'responses-direct'
        and access['profile'] == R17_NATIVE_PROFILE and access['executionId'] == state['executionId']
        and access['requestHash'] and access['attemptId'] and access['httpRequestBodySent'] is True
        and access['threadId'] is None and access['turnId'] is None and access['tools'] == 0
        and access['result'] == envelope and session != R6_AUTHOR_SESSION,
        'R17 source author must be its physical completed direct session, never the legacy writer alias')
    frames = stage['attachedFrames']; image_fields = ('id', 'episode', 'timeSeconds', 'videoSha256')
    attached = [{**{key: row[key] for key in image_fields}, 'path': row['file'], 'sha256': row['sha256']} for row in frames]
    _require(len(frames) == access['inputImages'] == len(access['attachedImages']) == 16
        and [{key: row.get(key) for key in attached[index]} for index, row in enumerate(access['attachedImages'])] == attached
        and all(row.get('type') == 'directInputImage' and row.get('status') == 'request_body_sent' for row in access['toolActivity'])
        and all(row['episode'] == episode and row['videoSha256'] == raw['videos'][0]['sha256'] for row in frames),
        'R17 source actual original PNG supply receipt changed')
    candidate = _r17_native_checkpoint(proof['candidate'])
    _require(proof['candidate']['key'] == 'candidate-body-' + suffix
        and candidate['binding'] == binding and candidate['classification'] == 'unreviewed_body'
        and candidate['writerSession'] == candidate['authorSession'] == R6_AUTHOR_SESSION
        and candidate['jointResponseSha256'] == raw['rawSha256']
        and candidate['sha256'] == v.digest(candidate['candidate'])
        and v.body(candidate['candidate'], episode) == body and candidate['candidate']['notes'] == author_notes,
        'R17 actual native candidate differs from its pending/HTTP/raw origin')
    _require(not v.length_issues(body, 10), 'R17 source body no longer meets unchanged template lengths')
    return proof


def _validate_r17_text_proof(workflow, p, body, author_notes):
    """Only the three actual R17 texts; nested R15 facts never become passes."""
    episode = body['episode']
    if episode == 4:
        return _validate_r17_native_text_proof(workflow, p, body, author_notes)
    proof = p.get('sourceTextProof')
    _require(episode in {1, 2} and p['version'] == R17_NATIVE_IMPORT_VERSION
        and p['sourceRunId'] == R17_NATIVE_SOURCE_RUN and p['sourceRevision'] == 17
        and p['sourceRuntimeFingerprint'] == R17_NATIVE_SOURCE_RUNTIME
        and p['sourceInputFingerprint'] == R17_NATIVE_SOURCE_INPUT
        and p['sourceClassification'] == 'pending', 'Only actual R17 nested pending texts may import')
    _require(isinstance(proof, dict) and set(proof) == {'classification', 'sourceImageId',
        'sourceCaptureSHA256', 'request', 'state', 'pending', 'origin'}
        and proof['classification'] == 'foreign_r17_nested_r15_pending_text_provenance'
        and proof['sourceImageId'] == R17_NATIVE_SOURCE_IMAGE
        and proof['sourceCaptureSHA256'] == R17_NATIVE_CAPTURE_SHA,
        'R17 nested text proof identity or shape changed')
    old, state = proof['request'], proof['state']
    fields = {'runId', 'jobId', 'kind', 'revision', 'inputFingerprint', 'requestHash', 'runtimeVersion',
        'runtimeFingerprint', 'runtimeSources', 'sourceManifestSHA256', 'status', 'quiescent',
        'process', 'processes', 'executionId', 'modelCalls'}
    _require(isinstance(old, dict) and 'workerToken' not in old and isinstance(state, dict)
        and set(state) == fields, 'R17 nested source contains unsupported/private fields')
    _request_identity(state, old, R17_NATIVE_SOURCE_RUN)
    _require(state['status'] in {'needs_review', 'stopped'} and state['quiescent'] is True
        and not state['process'] and not state['processes'] and state['modelCalls'] == 5
        and state['runtimeVersion'] == 'codex-outline-v1' and old['kind'] == 'original'
        and old['jobId'] == workflow.request['jobId'] == p['sourceJobId']
        and _compatible_digest(old) == _compatible_digest(workflow.request)
        and {k: x for k, x in workflow.request.items() if k.startswith('original')} == R17_NATIVE_FLAGS,
        'R17 nested terminal producer or current semantics changed')
    binding = _r17_native_binding(old, state)
    _require(binding == p['sourceContentBinding'], 'R17 nested content binding changed')
    pending, origin = (_r17_native_checkpoint(proof[name]) for name in ('pending', 'origin'))
    suffix = v.digest({'binding': binding, 'episode': episode}); expected = R17_NATIVE_NOTES[episode]
    _require(proof['pending']['key'] == p['sourceCheckpointKey'] == 'pending-body-' + suffix
        and proof['pending']['fileSHA256'] == p['sourceCheckpointSha256']
        and set(pending) == {'binding', 'pending', 'body', 'writerSession', 'authorNotes',
            'issues', 'feedback', 'repairSessions', 'sha256'}
        and pending['binding'] == binding and pending['pending'] is True
        and pending['writerSession'] == f'imported-draft-{episode}'
        and pending['issues'] == pending['feedback'] == pending['repairSessions'] == []
        and pending['sha256'] == v.digest({k: x for k, x in pending.items() if k != 'sha256'})
        and pending['body'] == body and pending['authorNotes'] == author_notes
        and len(author_notes) == expected['count'] and v.digest(author_notes) == expected['sha256']
        and v.digest(body) == expected['bodySHA256'] == p['sourceBodySha256']
        and proof['origin']['key'] == imported_origin_key(binding, episode),
        'R17 exact nested body, notes or origin checkpoint changed')
    source = SimpleNamespace(request=old, content_binding=binding, tolerance=10,
        ctx=SimpleNamespace(load_checkpoint=lambda key: None))
    validate_imported_origin(source, origin, body, f'imported-draft-{episode}',
        author_notes=author_notes, repair_sessions=[])
    _require(origin['draftImport']['sourceRuntimeFingerprint'] == R15_NATIVE_SOURCE_RUNTIME
        and origin['draftImport']['version'] == R15_NATIVE_IMPORT_VERSION
        and origin['inheritedApprovals'] == 0 and not v.length_issues(body, 10),
        'R17 nested source is not the exact unapproved R15 text origin')
    return proof



def _r18_native_binding(request, state):
    """Rebuild this inspected no-DraftAhead/parallel/direct producer exactly."""
    _require(state['runtimeFingerprint'] == R18_NATIVE_SOURCE_RUNTIME
        and state.get('sourceManifestSHA256') == R18_NATIVE_SOURCE_MANIFEST
        and request['revision'] == 18 and request['inputFingerprint'] == R18_NATIVE_SOURCE_INPUT
        and {k: x for k, x in request.items() if k.startswith('original')} == R18_NATIVE_FLAGS,
        'R18 exact source runtime/manifest/request/flags changed')
    sources = state['runtimeSources']
    code = {name: sources[name] for name in ('workflow.py', 'note_reconciliation.py', 'media_tools.py',
        'validation.py', 'prebuilt_evidence.py', 'name_evidence.py', 'proper_name_review.py')}
    for name, sha in sources.items():
        parts = name.split('/')
        if len(parts) == 3 and parts[0] == 'skills' and parts[2] == 'SKILL.md':
            code[parts[1]] = sha
    task_input = {k: x for k, x in request['input'].items() if k not in RESUME_FIELDS}
    binding = v.digest({'input': task_input, 'kind': request['kind'], 'model': request['model'],
        'effort': request['effort'], 'tolerance': request.get('tolerancePercent', 10),
        'runtimeFingerprint': state['runtimeFingerprint'], 'code': code})
    binding = v.digest({'base': binding, 'originalBoundedParallelAuthor': 'two-singleton-direct-authors-bounded-ready-v1'})
    binding = v.digest({'base': binding, 'authorCodeSha256': sources['autonomous_workflow.py'],
        'runtimeFingerprint': state['runtimeFingerprint']})
    for field, profile in (('originalBoundedDirectReview', 'original-seeded-direct-full-review-v3-bounded-transport'),
        ('authorProtocol', 'original-entity-subject-decisions-v2-r2'), ('originalLeanAuthorBody', 'original-lean-body-author-v1'),
        ('originalBoundedDirectAuthor', R18_NATIVE_PROFILE), ('originalDesktopDenseAuto', 'original-desktop-dense-auto-v1')):
        binding = v.digest({'base': binding, field: profile})
    binding = v.digest({'base': binding, 'focusedLengthResume': {'profile': 'same-run-lean-length-patch-v1',
        'codeSha256': sources['focused_length_resume.py']}})
    binding = v.digest({'base': binding, 'originalDesktopPromptCompact': 'desktop-dense-compact-prompt-v2'})
    _require(binding == R18_NATIVE_CONTENT_BINDING, 'R18 producer content binding differs from actual audited source')
    return binding

def _r18_native_checkpoint(row):
    _require(isinstance(row, dict) and set(row) == {'key', 'fileSHA256', 'value'}, 'R18 whole checkpoint proof missing')
    encoded = json.dumps({'key': row['key'], 'value': row['value']}, ensure_ascii=False, sort_keys=True).encode()
    _require(R18_NATIVE_CHECKPOINT_SHAS.get(row['key']) == row['fileSHA256'] == hashlib.sha256(encoded).hexdigest(),
        'R18 source checkpoint differs from exact actual atomic JSON bytes')
    return row['value']

def _validate_r18_native_text_proof(workflow, p, body, author_notes):
    proof = p.get('sourceTextProof'); episode = body['episode']
    _require(episode == 3 and p['version'] == R18_NATIVE_IMPORT_VERSION
        and p['sourceRunId'] == R18_NATIVE_SOURCE_RUN and p['sourceRevision'] == 18
        and p['sourceInputFingerprint'] == R18_NATIVE_SOURCE_INPUT
        and p['sourceRuntimeFingerprint'] == R18_NATIVE_SOURCE_RUNTIME and p['sourceClassification'] == 'pending',
        'Only the actual R18 episode 3 native unreviewed pending body may import')
    _require(isinstance(proof, dict) and set(proof) == {'classification', 'sourceImageId', 'sourceCaptureSHA256',
        'request', 'state', 'pending', 'journal', 'stage', 'model', 'candidate', 'authorAccess'}
        and proof['classification'] == 'foreign_r18_native_direct_pending_text_provenance'
        and proof['sourceImageId'] == R18_NATIVE_SOURCE_IMAGE and proof['sourceCaptureSHA256'] == R18_NATIVE_CAPTURE_SHA,
        'R18 native producer provenance shape/image/capture changed')
    old, state = proof['request'], proof['state']
    state_fields = {'runId', 'jobId', 'kind', 'revision', 'inputFingerprint', 'requestHash', 'runtimeVersion',
        'runtimeFingerprint', 'runtimeSources', 'sourceManifestSHA256', 'status', 'quiescent', 'process',
        'processes', 'executionId', 'modelCalls'}
    _require(isinstance(old, dict) and 'workerToken' not in old and isinstance(state, dict)
        and set(state) == state_fields, 'R18 text proof contains unsupported state or private request fields')
    _request_identity(state, old, R18_NATIVE_SOURCE_RUN)
    _require(state['status'] in {'needs_review', 'stopped'} and state['quiescent'] is True
        and not state['process'] and not state['processes'] and state['modelCalls'] == 8
        and state['runtimeVersion'] == 'codex-outline-v1' and old['kind'] == 'original'
        and old['jobId'] == workflow.request['jobId'] == p['sourceJobId']
        and _compatible_digest(old) == _compatible_digest(workflow.request)
        and {k: x for k, x in workflow.request.items() if k.startswith('original')} == R18_NATIVE_FLAGS,
        'R18 producer terminal identity or current original source settings changed')
    binding = _r18_native_binding(old, state)
    _require(binding == p['sourceContentBinding'], 'R18 text content binding changed')
    pending, journal, stage, model = (_r18_native_checkpoint(proof[name]) for name in ('pending', 'journal', 'stage', 'model'))
    suffix = v.digest({'binding': binding, 'episode': episode}); expected = R18_NATIVE_NOTES[episode]
    _require(proof['pending']['key'] == p['sourceCheckpointKey'] == 'pending-body-' + suffix
        and proof['pending']['fileSHA256'] == p['sourceCheckpointSha256']
        and set(pending) == {'binding', 'pending', 'body', 'writerSession', 'authorNotes', 'issues', 'feedback', 'repairSessions', 'sha256'}
        and pending['binding'] == binding and pending['pending'] is True
        and pending['writerSession'] == R6_AUTHOR_SESSION and pending['issues'] == pending['feedback'] == pending['repairSessions'] == []
        and pending['sha256'] == v.digest({k: x for k, x in pending.items() if k != 'sha256'})
        and pending['body'] == body and pending['authorNotes'] == author_notes
        and len(author_notes) == expected['count'] and v.digest(author_notes) == expected['sha256']
        and v.digest(body) == expected['bodySHA256'] == p['sourceBodySha256'],
        'R18 pending whole body/ordered notes/unchecked status changed')
    stage_binding = {'profile': R18_NATIVE_PROFILE, 'runId': state['runId'], 'executionId': state['executionId'],
        'binding': binding, 'jobId': old['jobId'], 'inputFingerprint': old['inputFingerprint'],
        'runtimeFingerprint': state['runtimeFingerprint'], 'model': old['model'], 'effort': old['effort'],
        'episodes': [episode], 'templateSha256': old['input']['template']['sha256']}
    _require(proof['stage']['key'] == 'direct-author-stage-' + v.digest(stage_binding)
        and all(stage.get(k) == x for k, x in stage_binding.items())
        and stage['sha256'] == v.digest({k: x for k, x in stage.items() if k != 'sha256'})
        and stage.get('classification') == 'unreviewed_author_source_transport'
        and stage.get('status') == 'completed_unreviewed' and stage.get('quiescent') is True
        and stage.get('factPass') is False and stage.get('tools') == stage.get('newFramesUsed') == 0,
        'R18 source direct stage is not the exact stopped unreviewed source request')
    _require(proof['journal']['key'] == stage['authorJournalKey'] == 'decisions-original-responses-' + binding
        and journal['binding'] == binding and journal['sha256'] == v.digest({k: x for k, x in journal.items() if k != 'sha256'}),
        'R18 native journal binding or whole source digest changed')
    rows = [row for row in journal['records'] if row['episodes'] == [episode]]
    _require(len(rows) == 1, 'R18 native raw author record is ambiguous or missing')
    raw = rows[0]
    _require(raw['sha256'] == v.digest({k: x for k, x in raw.items() if k != 'sha256'})
        and raw['state'] == 'validated_unreviewed_batch' and raw['invalidatedEpisodes'] == []
        and raw['protocolVersion'] == 'original-lean-body-author-v1'
        and raw['binding'] == binding and raw['runtimeFingerprint'] == state['runtimeFingerprint']
        and raw['jobId'] == old['jobId'] and raw['inputFingerprint'] == old['inputFingerprint']
        and raw['templateSha256'] == old['input']['template']['sha256']
        and len(raw['videos']) == 1 and set(raw['videos'][0]) == {'episode', 'sha256', 'durationSeconds'}
        and raw['videos'][0]['episode'] == episode
        and raw['videos'][0]['sha256'] == next(row['sha256'] for row in old['input']['videos'] if row['episode'] == episode)
        and type(raw['videos'][0]['durationSeconds']) in {int, float} and raw['videos'][0]['durationSeconds'] > 0
        and raw['rawSha256'] == stage['authorRawSha256'] == v.digest(raw['response']),
        'R18 lean raw is not bound to the actual original video/template')
    v.conform(raw['response'], v.schema('body_batch'))
    _require([row['episode'] for row in raw['response']['episodes']] == [episode], 'R18 raw body episode changed')
    raw_body = raw['response']['episodes'][0]
    _require(v.body(raw_body, episode) == body and raw_body['notes'] == author_notes,
        'R18 pending prose/ordered notes are not original model raw')
    envelope = stage['authorHTTPResponse']
    _require(stage['authorResponsePointer'] == '/bodyBatch' and envelope['status'] == 'body'
        and envelope['bodyBatch'] == raw['response'] and envelope['needsFrameIds'] == envelope['missingFields'] == envelope['episodeNotes'] == []
        and stage['authorHTTPResponseSha256'] == v.digest(envelope)
        and model['binding'] == _r15_native_run_binding(old, state) and model['session'] == stage['authorSession']
        and model['response'] == envelope and model['sha256'] == v.digest(envelope) and model['frameUsage'] == 0,
        'R18 body is not the real completed whole HTTP/model checkpoint response')
    access = proof['authorAccess']; session = stage['authorSession']
    _require(isinstance(access, dict) and set(access) == set(R18_NATIVE_SESSION_FIELDS)
        and v.digest(access) == R18_NATIVE_SESSION_SHA
        and stage['authorAccess'] == {name: access.get(name) for name in R18_NATIVE_ACCESS_FIELDS}
        and access['status'] == 'completed' and access['transport'] == 'responses-direct'
        and access['profile'] == R18_NATIVE_PROFILE and access['executionId'] == state['executionId']
        and access['requestHash'] and access['attemptId'] and access['httpRequestBodySent'] is True
        and access['threadId'] is None and access['turnId'] is None and access['tools'] == 0
        and access['result'] == envelope and session != R6_AUTHOR_SESSION,
        'R18 source author must be its physical completed direct session, never the legacy writer alias')
    frames = stage['attachedFrames']; image_fields = ('id', 'episode', 'timeSeconds', 'videoSha256')
    attached = [{**{key: row[key] for key in image_fields}, 'path': row['file'], 'sha256': row['sha256']} for row in frames]
    _require(len(frames) == access['inputImages'] == len(access['attachedImages']) == 16
        and [{key: row.get(key) for key in attached[index]} for index, row in enumerate(access['attachedImages'])] == attached
        and all(row.get('type') == 'directInputImage' and row.get('status') == 'request_body_sent' for row in access['toolActivity'])
        and all(row['episode'] == episode and row['videoSha256'] == raw['videos'][0]['sha256'] for row in frames),
        'R18 source actual original PNG supply receipt changed')
    candidate = _r18_native_checkpoint(proof['candidate'])
    _require(proof['candidate']['key'] == 'candidate-body-' + suffix
        and candidate['binding'] == binding and candidate['classification'] == 'unreviewed_body'
        and candidate['writerSession'] == candidate['authorSession'] == R6_AUTHOR_SESSION
        and candidate['jointResponseSha256'] == raw['rawSha256']
        and candidate['sha256'] == v.digest(candidate['candidate'])
        and v.body(candidate['candidate'], episode) == body and candidate['candidate']['notes'] == author_notes,
        'R18 actual native candidate differs from its pending/HTTP/raw origin')
    _require(not v.length_issues(body, 10), 'R18 source body no longer meets unchanged template lengths')
    return proof

def _validate_r18_text_proof(workflow, p, body, author_notes):
    """Only the four actual R18 texts; nested old facts never become passes."""
    episode = body['episode']
    if episode == 3:
        return _validate_r18_native_text_proof(workflow, p, body, author_notes)
    proof = p.get('sourceTextProof')
    _require(episode in {1, 2, 4} and p['version'] == R18_NATIVE_IMPORT_VERSION
        and p['sourceRunId'] == R18_NATIVE_SOURCE_RUN and p['sourceRevision'] == 18
        and p['sourceRuntimeFingerprint'] == R18_NATIVE_SOURCE_RUNTIME
        and p['sourceInputFingerprint'] == R18_NATIVE_SOURCE_INPUT
        and p['sourceClassification'] == 'pending', 'Only actual R18 nested pending texts may import')
    _require(isinstance(proof, dict) and set(proof) == {'classification', 'sourceImageId',
        'sourceCaptureSHA256', 'request', 'state', 'pending', 'origin'}
        and proof['classification'] == 'foreign_r18_nested_r17_pending_text_provenance'
        and proof['sourceImageId'] == R18_NATIVE_SOURCE_IMAGE
        and proof['sourceCaptureSHA256'] == R18_NATIVE_CAPTURE_SHA,
        'R18 nested text proof identity or shape changed')
    old, state = proof['request'], proof['state']
    fields = {'runId', 'jobId', 'kind', 'revision', 'inputFingerprint', 'requestHash', 'runtimeVersion',
        'runtimeFingerprint', 'runtimeSources', 'sourceManifestSHA256', 'status', 'quiescent',
        'process', 'processes', 'executionId', 'modelCalls'}
    _require(isinstance(old, dict) and 'workerToken' not in old and isinstance(state, dict)
        and set(state) == fields, 'R18 nested source contains unsupported/private fields')
    _request_identity(state, old, R18_NATIVE_SOURCE_RUN)
    _require(state['status'] in {'needs_review', 'stopped'} and state['quiescent'] is True
        and not state['process'] and not state['processes'] and state['modelCalls'] == 8
        and state['runtimeVersion'] == 'codex-outline-v1' and old['kind'] == 'original'
        and old['jobId'] == workflow.request['jobId'] == p['sourceJobId']
        and _compatible_digest(old) == _compatible_digest(workflow.request)
        and {k: x for k, x in workflow.request.items() if k.startswith('original')} == R18_NATIVE_FLAGS,
        'R18 nested terminal producer or current semantics changed')
    binding = _r18_native_binding(old, state)
    _require(binding == p['sourceContentBinding'], 'R18 nested content binding changed')
    pending, origin = (_r18_native_checkpoint(proof[name]) for name in ('pending', 'origin'))
    suffix = v.digest({'binding': binding, 'episode': episode}); expected = R18_NATIVE_NOTES[episode]
    _require(proof['pending']['key'] == p['sourceCheckpointKey'] == 'pending-body-' + suffix
        and proof['pending']['fileSHA256'] == p['sourceCheckpointSha256']
        and set(pending) == {'binding', 'pending', 'body', 'writerSession', 'authorNotes',
            'issues', 'feedback', 'repairSessions', 'sha256'}
        and pending['binding'] == binding and pending['pending'] is True
        and pending['writerSession'] == f'imported-draft-{episode}'
        and pending['issues'] == pending['feedback'] == pending['repairSessions'] == []
        and pending['sha256'] == v.digest({k: x for k, x in pending.items() if k != 'sha256'})
        and pending['body'] == body and pending['authorNotes'] == author_notes
        and len(author_notes) == expected['count'] and v.digest(author_notes) == expected['sha256']
        and v.digest(body) == expected['bodySHA256'] == p['sourceBodySha256']
        and proof['origin']['key'] == imported_origin_key(binding, episode),
        'R18 exact nested body, notes or origin checkpoint changed')
    source = SimpleNamespace(request=old, content_binding=binding, tolerance=10,
        ctx=SimpleNamespace(load_checkpoint=lambda key: None))
    validate_imported_origin(source, origin, body, f'imported-draft-{episode}',
        author_notes=author_notes, repair_sessions=[])
    _require(origin['draftImport']['sourceRuntimeFingerprint'] == R17_NATIVE_SOURCE_RUNTIME
        and origin['draftImport']['version'] == R17_NATIVE_IMPORT_VERSION
        and origin['inheritedApprovals'] == 0 and not v.length_issues(body, 10),
        'R18 nested source is not the exact unapproved R17 text origin')
    return proof

class DraftImporter:
    def __init__(self, context):
        self.ctx = context
        self.store = context.store
        self.current_id = context.run_id
        self.prior_id = context.draft_source_run_id
        self.root = self.store.root.resolve()
        self.current_dir = self.store.directory(self.current_id)
        self.prior_dir = self.store.directory(self.prior_id)

    def _checkpoint(self, key):
        value, file_sha = _json_file(self.prior_dir / 'checkpoints' / (v.digest(key) + '.json'), self.root, optional=True)
        if value is None:
            return None, None
        _require(isinstance(value, dict) and set(value) == {'key', 'value'} and value['key'] == key,
                 "来源检查点键不匹配")
        _require(isinstance(value['value'], dict), "来源检查点不是对象")
        return value['value'], file_sha

    def _verify_inputs(self, old, new, *, producer_runtime=None):
        for field in ('jobId', 'kind', 'model', 'effort', 'title', 'tolerancePercent', 'configVersion'):
            _require(old.get(field) == new.get(field), "版本升级改变了任务语义设置：" + field)
        config_version=old.get('configVersion','codex-outline-v1') if producer_runtime in {
            DESKTOP_RPCFIX_SOURCE_RUNTIME, R6_AUTO_COMPACT_SOURCE_RUNTIME, R7_DOMAIN_SOURCE_RUNTIME, R8_SOURCE_RUNTIME, R9_SOURCE_RUNTIME, R10_SOURCE_RUNTIME, R11_SOURCE_RUNTIME, R12_SOURCE_RUNTIME, R15_NATIVE_SOURCE_RUNTIME, R17_NATIVE_SOURCE_RUNTIME, R18_NATIVE_SOURCE_RUNTIME} else old.get('configVersion')
        _require(config_version == 'codex-outline-v1', "来源配置版本不受支持")
        old_input = {key: value for key, value in old['input'].items() if key not in RESUME_FIELDS}
        new_input = {key: value for key, value in new['input'].items() if key not in RESUME_FIELDS}
        _require(old_input == new_input, "版本升级改变了实质输入，不能沿用正文文字")
        # This legacy entry point did not bind the subtitle file itself by SHA.
        _require(not new_input.get('subtitleEvidence'), "外置字幕缺少已审计的文件摘要绑定，不能跨版本导入")
        files = [new_input['template']]
        if new['kind'] == 'original':
            videos = new_input['videos']
            _require(new_input['expectedEpisodes'] == sorted(video['episode'] for video in videos), "输入视频集号不一致")
            _require(len({video['episode'] for video in videos}) == len(videos), "输入视频集号重复")
            files.extend(videos)
            files.extend(new_input.get('denseOCR', []))
        else:
            source = new_input['source']
            _require(v.digest(source['document']) == source['documentSha256'], "原文大纲内容摘要不一致")
            files.append(new_input['replacement'])
        for reference in files:
            self.ctx.require_active()
            path = _plain_path(Path(reference['path']), Path(self.ctx.source_root))
            _require(media.sha256(path) == reference['sha256'], "当前原材料文件摘要已经改变")
        return v.digest({'kind': new['kind'], 'input': new_input,
                         'model': new['model'], 'effort': new['effort'],
                         'title': new['title'], 'tolerance': new['tolerancePercent'],
                         'configVersion': config_version})

    def _binding(self, request, state, episodes, mapping, rows, fresh_mapping):
        self.mapping_comparison = None
        if state['runtimeFingerprint'] == R18_NATIVE_SOURCE_RUNTIME:
            _require(episodes == request['input']['expectedEpisodes'], 'R18 current episode set changed')
            return _r18_native_binding(request, state)
        if state['runtimeFingerprint'] == R17_NATIVE_SOURCE_RUNTIME:
            _require(episodes == request['input']['expectedEpisodes'], 'R17 current episode set changed')
            return _r17_native_binding(request, state)
        if state['runtimeFingerprint'] == R15_NATIVE_SOURCE_RUNTIME:
            _require(episodes == request['input']['expectedEpisodes'], 'R15 current episode set changed')
            return _r15_native_binding(request, state)
        base = _base_binding(request, state)
        if request['kind'] == 'original':
            _require(episodes == request['input']['expectedEpisodes'], "来源原文集号与当前不一致")
            binding=v.digest({'base': base, 'authorCodeSha256': state['runtimeSources']['autonomous_workflow.py'],
                              'runtimeFingerprint': state['runtimeFingerprint']})
            if state['runtimeFingerprint']==DESKTOP_RPCFIX_SOURCE_RUNTIME:
                _require(all(request.get(key) is True for key in ('originalFactDecisions','originalLeanAuthorBody','originalDesktopOCR'))
                    and all(request.get(key,False) is False for key in ('originalJointAuthor','originalNativeFramePresentation',
                        'originalSubtitleStripNavigation','originalDesktopDenseAuto','originalDesktopPromptCompact')),
                    'Desktop RPCfix producer profile mismatch')
                # Reconstruct only this frozen producer's inspected algorithm.
                binding=v.digest({'base':binding,'authorProtocol':'original-entity-subject-decisions-v2-r2'})
                binding=v.digest({'base':binding,'originalLeanAuthorBody':'original-lean-body-author-v1'})
                binding=v.digest({'base':binding,'originalDesktopOCR':'original-desktop-dense-ocr-v1'})
            if state['runtimeFingerprint'] in {R6_AUTO_COMPACT_SOURCE_RUNTIME, R7_DOMAIN_SOURCE_RUNTIME, R8_SOURCE_RUNTIME, R9_SOURCE_RUNTIME, R10_SOURCE_RUNTIME, R11_SOURCE_RUNTIME, R12_SOURCE_RUNTIME}:
                if state['runtimeFingerprint'] in {R11_SOURCE_RUNTIME, R12_SOURCE_RUNTIME}:
                    _require(request.get('originalBoundedDirectReview') is True, 'Exact direct producer flag mismatch')
                    binding=v.digest({'base':binding,'originalBoundedDirectReview': (R12_DIRECT_PROFILE if state['runtimeFingerprint'] == R12_SOURCE_RUNTIME else 'original-bounded-direct-full-review-v1')})
                _require(request['kind'] == 'original' and request.get('model') == 'gpt-6.1-sol'
                    and request.get('effort') == 'ultra' and request.get('tolerancePercent') == 10
                    and all(request.get(key) is True for key in ('originalFactDecisions', 'originalLeanAuthorBody',
                        'originalDesktopDenseAuto', 'originalDesktopPromptCompact', 'originalDraftAhead'))
                    and all(request.get(key, False) is False for key in ('originalJointAuthor', 'originalDesktopOCR',
                        'originalNativeFramePresentation', 'originalSubtitleStripNavigation'))
                    and (state['runtimeFingerprint'] in DOMAIN_SOURCE_MANIFESTS or not any(
                        key in request['input'] for key in ('resumeFromRunId', 'previousInputFingerprint'))),
                    'R6 auto compact producer profile mismatch')
                binding=v.digest({'base':binding,'authorProtocol':'original-entity-subject-decisions-v2-r2'})
                binding=v.digest({'base':binding,'originalLeanAuthorBody':'original-lean-body-author-v1'})
                binding=v.digest({'base':binding,'originalDesktopDenseAuto':'original-desktop-dense-auto-v1'})
                binding=v.digest({'base':binding,'focusedLengthResume':{'profile':'same-run-lean-length-patch-v1',
                    'codeSha256':state['runtimeSources']['focused_length_resume.py']}})
                binding=v.digest({'base':binding,'originalDesktopPromptCompact':'desktop-dense-compact-prompt-v2'})
                if state['runtimeFingerprint'] in DOMAIN_SOURCE_MANIFESTS:
                    _require(state.get('sourceManifestSHA256') == DOMAIN_SOURCE_MANIFESTS[state['runtimeFingerprint']]
                        and request.get('originalDomainReviewParallel') is (state['runtimeFingerprint'] not in {R9_SOURCE_RUNTIME, R10_SOURCE_RUNTIME, R11_SOURCE_RUNTIME, R12_SOURCE_RUNTIME}),
                        'Exact text-source manifest/full-or-domain profile mismatch')
                    if state['runtimeFingerprint'] not in {R9_SOURCE_RUNTIME, R10_SOURCE_RUNTIME, R11_SOURCE_RUNTIME, R12_SOURCE_RUNTIME}:
                        binding=v.digest({'base':binding,'independentReview':'original-three-independent-domain-review-v1'})
            return binding
        _require(fresh_mapping, "替换任务尚未从原表独立重新核对完整映射")
        saved, _ = self._checkpoint('mapping-review-' + base)
        _require(saved is not None and saved.get('binding') == base,
                 "来源没有可验证的实际替换映射")
        _require(saved.get('sha256') == v.digest({key: value for key, value in saved.items() if key != 'sha256'}),
                 "来源替换映射检查点摘要不一致")
        _require(saved.get('pending') is False and saved.get('issues') == [], "来源替换映射仍有待处理问题")
        _require(type(saved.get('generation')) is int and saved['generation'] >= 0, "来源映射代次无效")
        # The backend may include the mapping on the new retry even when the
        # source request did not. The durable mapping-review checkpoint is the
        # actual old mapping authority; its complete value still reconstructs
        # the old body binding even if the new explanation is phrased anew.
        available = [row['episode'] for row in request['input']['source']['document']['episodes']]
        _require(v.mapping(saved['mapping'], rows, available) == episodes == v.mapping(mapping, rows, available),
                 "新旧替换映射集数不同")
        structure = _mapping_structure(mapping)
        _require(structure == _mapping_structure(saved['mapping']), "当前重新核定的实际替换映射与旧映射不同")
        # This comparison authorizes unreviewed text only. Even contradictory
        # prose is not asserted equivalent: all current source/rule checks and
        # repairs still run, and no approval or prior reasoning is imported.
        self.mapping_comparison = {
            'structuralMappingMatched': True,
            'explanatoryTextChanged': _canonical_mapping(mapping) != _canonical_mapping(saved['mapping']),
            'semanticEquivalence': 'not_asserted',
            'structureSha256': v.digest(structure),
            'sourceMappingSha256': v.digest(saved['mapping']),
            'currentMappingSha256': v.digest(mapping),
            'sourceMapping': deepcopy(saved['mapping']),
            'currentMapping': deepcopy(mapping),
        }
        return v.digest({'base': base, 'mapping': saved['mapping'], 'mappingGeneration': saved['generation']})

    def _body(self, binding, episode, *, retain_notes=False, unreviewed_only=False, writer_session=None):
        suffix = v.digest({'binding': binding, 'episode': episode})
        pending, file_sha = self._checkpoint('pending-body-' + suffix)
        selected = None; author_notes=[]
        if pending is not None:
            _require(pending.get('binding') == binding and pending.get('sha256') == v.digest(
                {key: value for key, value in pending.items() if key != 'sha256'}), "来源待审稿摘要或版本绑定错误")
            _require(type(pending.get('pending')) is bool, "来源待审稿状态无效")
            if pending['pending']:
                if unreviewed_only:
                    _require(pending.get('writerSession') == writer_session, 'R6 pending writer mismatch')
                selected = ('pending-body-' + suffix, pending['body'], file_sha, 'pending')
                if retain_notes:author_notes=deepcopy(pending.get('authorNotes'))
            else:
                _require(set(pending) == {'binding', 'pending', 'sha256'}, "来源已关闭待审标记无效")
        if selected is None and not unreviewed_only:
            approved, file_sha = self._checkpoint('approved-body-' + suffix)
            if approved is not None:
                body = approved.get('body')
                passed = approved.get('pass', {})
                _require(approved.get('binding') == binding and approved.get('sha256') == v.digest(body), "来源正文摘要或版本绑定错误")
                _require(passed.get('passed') is True and passed.get('episode') == episode
                         and passed.get('bodySha256') == v.digest(body)
                         and passed.get('counts') == {field: v.count(body[field]) for field in v.TARGETS},
                         "来源正文原始收据与文字不一致")
                selected = ('approved-body-' + suffix, body, file_sha, 'approved-text-only')
                if retain_notes:author_notes=deepcopy(approved.get('noteReconciliation',{}).get('authorNotes',approved.get('notes',[])))
        if selected is None:
            candidate, file_sha = self._checkpoint('candidate-body-' + suffix)
            if candidate is not None:
                _require(candidate.get('binding') == binding and candidate.get('classification') == 'unreviewed_body'
                         and candidate.get('writerSession') == (writer_session or ('original-desktop-ocr-author' if retain_notes else 'original-author-continuous'))
                         and candidate.get('sha256') == v.digest(candidate.get('candidate')),
                         "来源候选摘要、类别或版本绑定错误")
                selected = ('candidate-body-' + suffix, candidate['candidate'], file_sha, 'candidate')
                if retain_notes:author_notes=deepcopy(candidate['candidate'].get('notes'))
        if selected is None:
            return None
        key, raw, file_sha, classification = selected
        canonical = v.body({'kind': 'episode_body', **raw, 'notes': []}, episode)
        if unreviewed_only:
            _require(not v.length_issues(canonical, 10), 'R6 draft lengths require normal current generation')
        allowed = {'kind', 'episode', 'summary', 'synopsis', 'content', 'notes'} if classification == 'candidate' else set(canonical) | {'kind', 'notes'}
        _require(set(raw).issubset(allowed), "来源文字包含非正文状态")
        result={'body': canonical, 'sourceCheckpointKey': key, 'sourceCheckpointSha256': file_sha,
                'sourceBodySha256': v.digest(raw), 'sourceClassification': classification}
        if retain_notes:
            _require(isinstance(author_notes,list) and all(isinstance(note,str) for note in author_notes),
                     'Desktop source notes malformed')
            _require(all(raw[field]==canonical[field] for field in v.TARGETS),'Desktop body text would change during import')
            result['authorNotes']=author_notes
        return result

    def _r15_native_body(self, binding, episode, request, state):
        suffix = v.digest({'binding': binding, 'episode': episode})
        _require(self.prior_id == R15_NATIVE_SOURCE_RUN, 'R15 native producer run is not the actual audited source')
        if episode not in R15_NATIVE_NOTES:
            _require(all(self._checkpoint(prefix + suffix)[0] is None for prefix in
                ('pending-body-', 'candidate-body-', 'approved-body-')), 'Unexpected R15 text outside two actual pending episodes')
            return None
        _require(self._checkpoint('approved-body-' + suffix)[0] is None, 'R15 source old approval may not be imported')
        result = self._body(binding, episode, retain_notes=True, unreviewed_only=True, writer_session=R6_AUTHOR_SESSION)
        _require(result is not None and result['sourceClassification'] == 'pending', 'R15 native exact pending source missing')
        stage_binding = {'profile': R15_NATIVE_PROFILE, 'runId': state['runId'], 'executionId': state['executionId'],
            'binding': binding, 'jobId': request['jobId'], 'inputFingerprint': request['inputFingerprint'],
            'runtimeFingerprint': state['runtimeFingerprint'], 'model': request['model'], 'effort': request['effort'],
            'episodes': [episode], 'templateSha256': request['input']['template']['sha256']}
        stage_key = 'direct-author-stage-' + v.digest(stage_binding)
        stage, stage_sha = self._checkpoint(stage_key)
        _require(isinstance(stage, dict) and stage.get('authorSession'), 'R15 exact direct stage origin missing')
        matches = []
        for key in R15_NATIVE_CHECKPOINT_SHAS:
            if key.startswith('model-'):
                model, file_sha = self._checkpoint(key)
                if isinstance(model, dict) and model.get('session') == stage['authorSession']:
                    matches.append({'key': key, 'fileSHA256': file_sha, 'value': model})
        _require(len(matches) == 1, 'R15 physical direct author model origin ambiguous or missing')
        journal_key = 'decisions-original-responses-' + binding
        journal, journal_sha = self._checkpoint(journal_key)
        pending, pending_sha = self._checkpoint(result['sourceCheckpointKey'])
        state_fields = ('runId', 'jobId', 'kind', 'revision', 'inputFingerprint', 'requestHash', 'runtimeVersion',
            'runtimeFingerprint', 'runtimeSources', 'sourceManifestSHA256', 'status', 'quiescent', 'process',
            'processes', 'executionId', 'modelCalls')
        physical = state.get('sessions', {}).get(stage['authorSession'])
        _require(isinstance(physical, dict), 'R15 physical direct session missing; no synthetic legacy alias accepted')
        proof = {'classification': 'foreign_r15_native_direct_pending_text_provenance',
            'sourceImageId': R15_NATIVE_SOURCE_IMAGE, 'sourceCaptureSHA256': R15_NATIVE_CAPTURE_SHA,
            'request': {k: deepcopy(x) for k, x in request.items() if k != 'workerToken'},
            'state': {k: deepcopy(state.get(k)) for k in state_fields},
            'pending': {'key': result['sourceCheckpointKey'], 'fileSHA256': pending_sha, 'value': pending},
            'journal': {'key': journal_key, 'fileSHA256': journal_sha, 'value': journal},
            'stage': {'key': stage_key, 'fileSHA256': stage_sha, 'value': stage}, 'model': matches[0],
            'authorAccess': {k: deepcopy(physical.get(k)) for k in R15_NATIVE_SESSION_FIELDS}}
        provenance = {**{k: result[k] for k in ('sourceCheckpointKey', 'sourceCheckpointSha256', 'sourceBodySha256', 'sourceClassification')},
            'version': R15_NATIVE_IMPORT_VERSION, 'sourceRunId': self.prior_id, 'sourceRevision': request['revision'],
            'sourceRuntimeFingerprint': state['runtimeFingerprint'], 'sourceJobId': request['jobId'],
            'sourceInputFingerprint': request['inputFingerprint'], 'sourceContentBinding': binding, 'sourceTextProof': proof}
        _validate_r15_native_text_proof(SimpleNamespace(request=self.ctx.request), provenance, result['body'], result['authorNotes'])
        result['sourceTextProof'] = proof
        return result

    def _r17_native_body(self, binding, episode, request, state):
        suffix = v.digest({'binding': binding, 'episode': episode})
        _require(self.prior_id == R17_NATIVE_SOURCE_RUN, 'R17 native producer run is not the actual audited source')
        if episode not in R17_NATIVE_NOTES:
            _require(all(self._checkpoint(prefix + suffix)[0] is None for prefix in
                ('pending-body-', 'candidate-body-', 'approved-body-')), 'Unexpected R17 native text outside the actual pending episode')
            return None
        _require(self._checkpoint('approved-body-' + suffix)[0] is None, 'R17 source old approval may not be imported')
        result = self._body(binding, episode, retain_notes=True, unreviewed_only=True, writer_session=R6_AUTHOR_SESSION)
        _require(result is not None and result['sourceClassification'] == 'pending', 'R17 native exact pending source missing')
        stage_binding = {'profile': R17_NATIVE_PROFILE, 'runId': state['runId'], 'executionId': state['executionId'],
            'binding': binding, 'jobId': request['jobId'], 'inputFingerprint': request['inputFingerprint'],
            'runtimeFingerprint': state['runtimeFingerprint'], 'model': request['model'], 'effort': request['effort'],
            'episodes': [episode], 'templateSha256': request['input']['template']['sha256']}
        stage_key = 'direct-author-stage-' + v.digest(stage_binding)
        stage, stage_sha = self._checkpoint(stage_key)
        _require(isinstance(stage, dict) and stage.get('authorSession'), 'R17 exact direct stage origin missing')
        matches = []
        for key in R17_NATIVE_CHECKPOINT_SHAS:
            if key.startswith('model-'):
                model, file_sha = self._checkpoint(key)
                if isinstance(model, dict) and model.get('session') == stage['authorSession']:
                    matches.append({'key': key, 'fileSHA256': file_sha, 'value': model})
        _require(len(matches) == 1, 'R17 physical direct author model origin ambiguous or missing')
        journal_key = 'decisions-original-responses-' + binding
        journal, journal_sha = self._checkpoint(journal_key)
        pending, pending_sha = self._checkpoint(result['sourceCheckpointKey'])
        state_fields = ('runId', 'jobId', 'kind', 'revision', 'inputFingerprint', 'requestHash', 'runtimeVersion',
            'runtimeFingerprint', 'runtimeSources', 'sourceManifestSHA256', 'status', 'quiescent', 'process',
            'processes', 'executionId', 'modelCalls')
        physical = state.get('sessions', {}).get(stage['authorSession'])
        _require(isinstance(physical, dict), 'R17 physical direct session missing; no synthetic legacy alias accepted')
        proof = {'classification': 'foreign_r17_native_direct_pending_text_provenance',
            'sourceImageId': R17_NATIVE_SOURCE_IMAGE, 'sourceCaptureSHA256': R17_NATIVE_CAPTURE_SHA,
            'request': {k: deepcopy(x) for k, x in request.items() if k != 'workerToken'},
            'state': {k: deepcopy(state.get(k)) for k in state_fields},
            'pending': {'key': result['sourceCheckpointKey'], 'fileSHA256': pending_sha, 'value': pending},
            'journal': {'key': journal_key, 'fileSHA256': journal_sha, 'value': journal},
            'stage': {'key': stage_key, 'fileSHA256': stage_sha, 'value': stage}, 'model': matches[0],
            'authorAccess': {k: deepcopy(physical.get(k)) for k in R17_NATIVE_SESSION_FIELDS}}
        candidate_key = 'candidate-body-' + suffix
        candidate, candidate_sha = self._checkpoint(candidate_key)
        proof['candidate'] = {'key': candidate_key, 'fileSHA256': candidate_sha, 'value': candidate}
        provenance = {**{k: result[k] for k in ('sourceCheckpointKey', 'sourceCheckpointSha256', 'sourceBodySha256', 'sourceClassification')},
            'version': R17_NATIVE_IMPORT_VERSION, 'sourceRunId': self.prior_id, 'sourceRevision': request['revision'],
            'sourceRuntimeFingerprint': state['runtimeFingerprint'], 'sourceJobId': request['jobId'],
            'sourceInputFingerprint': request['inputFingerprint'], 'sourceContentBinding': binding, 'sourceTextProof': proof}
        _validate_r17_native_text_proof(SimpleNamespace(request=self.ctx.request), provenance, result['body'], result['authorNotes'])
        result['sourceTextProof'] = proof
        return result

    def _r17_body(self, binding, episode, request, state):
        _require(self.prior_id == R17_NATIVE_SOURCE_RUN, 'R17 actual producer run changed')
        suffix = v.digest({'binding': binding, 'episode': episode})
        _require(self._checkpoint('approved-body-' + suffix)[0] is None,
            'R17 old approval cannot become imported text')
        _require(self._checkpoint(_repair_key(binding, episode))[0] is None,
            'R17 did not have actual repair chains; a new chain is not admitted')
        if episode == 4:
            return self._r17_native_body(binding, episode, request, state)
        if episode not in {1, 2}:
            _require(all(self._checkpoint(prefix + suffix)[0] is None for prefix in
                ('pending-body-', 'candidate-body-')), 'R17 has no actual text for this episode')
            return None
        _require(self._checkpoint('candidate-body-' + suffix)[0] is None,
            'R17 nested source has no native author candidate')
        result = self._body(binding, episode, retain_notes=True, unreviewed_only=True,
            writer_session=f'imported-draft-{episode}')
        _require(result is not None and result['sourceClassification'] == 'pending',
            'R17 exact nested pending source missing')
        pending, pending_sha = self._checkpoint(result['sourceCheckpointKey'])
        origin_key = imported_origin_key(binding, episode)
        origin, origin_sha = self._checkpoint(origin_key)
        fields = ('runId', 'jobId', 'kind', 'revision', 'inputFingerprint', 'requestHash', 'runtimeVersion',
            'runtimeFingerprint', 'runtimeSources', 'sourceManifestSHA256', 'status', 'quiescent',
            'process', 'processes', 'executionId', 'modelCalls')
        proof = {'classification': 'foreign_r17_nested_r15_pending_text_provenance',
            'sourceImageId': R17_NATIVE_SOURCE_IMAGE, 'sourceCaptureSHA256': R17_NATIVE_CAPTURE_SHA,
            'request': {k: deepcopy(x) for k, x in request.items() if k != 'workerToken'},
            'state': {k: deepcopy(state.get(k)) for k in fields},
            'pending': {'key': result['sourceCheckpointKey'], 'fileSHA256': pending_sha, 'value': pending},
            'origin': {'key': origin_key, 'fileSHA256': origin_sha, 'value': origin}}
        provenance = {**{k: result[k] for k in ('sourceCheckpointKey', 'sourceCheckpointSha256',
            'sourceBodySha256', 'sourceClassification')}, 'version': R17_NATIVE_IMPORT_VERSION,
            'sourceRunId': self.prior_id, 'sourceRevision': request['revision'],
            'sourceRuntimeFingerprint': state['runtimeFingerprint'], 'sourceJobId': request['jobId'],
            'sourceInputFingerprint': request['inputFingerprint'], 'sourceContentBinding': binding,
            'sourceTextProof': proof}
        _validate_r17_text_proof(SimpleNamespace(request=self.ctx.request), provenance,
            result['body'], result['authorNotes'])
        result['sourceTextProof'] = proof
        return result

    def _r18_native_body(self, binding, episode, request, state):
        suffix = v.digest({'binding': binding, 'episode': episode})
        _require(self.prior_id == R18_NATIVE_SOURCE_RUN, 'R18 native producer run is not the actual audited source')
        if episode not in R18_NATIVE_NOTES:
            _require(all(self._checkpoint(prefix + suffix)[0] is None for prefix in
                ('pending-body-', 'candidate-body-', 'approved-body-')), 'Unexpected R18 native text outside the actual pending episode')
            return None
        _require(self._checkpoint('approved-body-' + suffix)[0] is None, 'R18 source old approval may not be imported')
        result = self._body(binding, episode, retain_notes=True, unreviewed_only=True, writer_session=R6_AUTHOR_SESSION)
        _require(result is not None and result['sourceClassification'] == 'pending', 'R18 native exact pending source missing')
        stage_binding = {'profile': R18_NATIVE_PROFILE, 'runId': state['runId'], 'executionId': state['executionId'],
            'binding': binding, 'jobId': request['jobId'], 'inputFingerprint': request['inputFingerprint'],
            'runtimeFingerprint': state['runtimeFingerprint'], 'model': request['model'], 'effort': request['effort'],
            'episodes': [episode], 'templateSha256': request['input']['template']['sha256']}
        stage_key = 'direct-author-stage-' + v.digest(stage_binding)
        stage, stage_sha = self._checkpoint(stage_key)
        _require(isinstance(stage, dict) and stage.get('authorSession'), 'R18 exact direct stage origin missing')
        matches = []
        for key in R18_NATIVE_CHECKPOINT_SHAS:
            if key.startswith('model-'):
                model, file_sha = self._checkpoint(key)
                if isinstance(model, dict) and model.get('session') == stage['authorSession']:
                    matches.append({'key': key, 'fileSHA256': file_sha, 'value': model})
        _require(len(matches) == 1, 'R18 physical direct author model origin ambiguous or missing')
        journal_key = 'decisions-original-responses-' + binding
        journal, journal_sha = self._checkpoint(journal_key)
        pending, pending_sha = self._checkpoint(result['sourceCheckpointKey'])
        state_fields = ('runId', 'jobId', 'kind', 'revision', 'inputFingerprint', 'requestHash', 'runtimeVersion',
            'runtimeFingerprint', 'runtimeSources', 'sourceManifestSHA256', 'status', 'quiescent', 'process',
            'processes', 'executionId', 'modelCalls')
        physical = state.get('sessions', {}).get(stage['authorSession'])
        _require(isinstance(physical, dict), 'R18 physical direct session missing; no synthetic legacy alias accepted')
        proof = {'classification': 'foreign_r18_native_direct_pending_text_provenance',
            'sourceImageId': R18_NATIVE_SOURCE_IMAGE, 'sourceCaptureSHA256': R18_NATIVE_CAPTURE_SHA,
            'request': {k: deepcopy(x) for k, x in request.items() if k != 'workerToken'},
            'state': {k: deepcopy(state.get(k)) for k in state_fields},
            'pending': {'key': result['sourceCheckpointKey'], 'fileSHA256': pending_sha, 'value': pending},
            'journal': {'key': journal_key, 'fileSHA256': journal_sha, 'value': journal},
            'stage': {'key': stage_key, 'fileSHA256': stage_sha, 'value': stage}, 'model': matches[0],
            'authorAccess': {k: deepcopy(physical.get(k)) for k in R18_NATIVE_SESSION_FIELDS}}
        candidate_key = 'candidate-body-' + suffix
        candidate, candidate_sha = self._checkpoint(candidate_key)
        proof['candidate'] = {'key': candidate_key, 'fileSHA256': candidate_sha, 'value': candidate}
        provenance = {**{k: result[k] for k in ('sourceCheckpointKey', 'sourceCheckpointSha256', 'sourceBodySha256', 'sourceClassification')},
            'version': R18_NATIVE_IMPORT_VERSION, 'sourceRunId': self.prior_id, 'sourceRevision': request['revision'],
            'sourceRuntimeFingerprint': state['runtimeFingerprint'], 'sourceJobId': request['jobId'],
            'sourceInputFingerprint': request['inputFingerprint'], 'sourceContentBinding': binding, 'sourceTextProof': proof}
        _validate_r18_native_text_proof(SimpleNamespace(request=self.ctx.request), provenance, result['body'], result['authorNotes'])
        result['sourceTextProof'] = proof
        return result

    def _r18_body(self, binding, episode, request, state):
        _require(self.prior_id == R18_NATIVE_SOURCE_RUN, 'R18 actual producer run changed')
        suffix = v.digest({'binding': binding, 'episode': episode})
        _require(self._checkpoint('approved-body-' + suffix)[0] is None,
            'R18 old approval cannot become imported text')
        _require(self._checkpoint(_repair_key(binding, episode))[0] is None,
            'R18 did not have actual repair chains; a new chain is not admitted')
        if episode == 3:
            return self._r18_native_body(binding, episode, request, state)
        if episode not in {1, 2, 4}:
            _require(all(self._checkpoint(prefix + suffix)[0] is None for prefix in
                ('pending-body-', 'candidate-body-')), 'R18 has no actual text for this episode')
            return None
        _require(self._checkpoint('candidate-body-' + suffix)[0] is None,
            'R18 nested source has no native author candidate')
        result = self._body(binding, episode, retain_notes=True, unreviewed_only=True,
            writer_session=f'imported-draft-{episode}')
        _require(result is not None and result['sourceClassification'] == 'pending',
            'R18 exact nested pending source missing')
        pending, pending_sha = self._checkpoint(result['sourceCheckpointKey'])
        origin_key = imported_origin_key(binding, episode)
        origin, origin_sha = self._checkpoint(origin_key)
        fields = ('runId', 'jobId', 'kind', 'revision', 'inputFingerprint', 'requestHash', 'runtimeVersion',
            'runtimeFingerprint', 'runtimeSources', 'sourceManifestSHA256', 'status', 'quiescent',
            'process', 'processes', 'executionId', 'modelCalls')
        proof = {'classification': 'foreign_r18_nested_r17_pending_text_provenance',
            'sourceImageId': R18_NATIVE_SOURCE_IMAGE, 'sourceCaptureSHA256': R18_NATIVE_CAPTURE_SHA,
            'request': {k: deepcopy(x) for k, x in request.items() if k != 'workerToken'},
            'state': {k: deepcopy(state.get(k)) for k in fields},
            'pending': {'key': result['sourceCheckpointKey'], 'fileSHA256': pending_sha, 'value': pending},
            'origin': {'key': origin_key, 'fileSHA256': origin_sha, 'value': origin}}
        provenance = {**{k: result[k] for k in ('sourceCheckpointKey', 'sourceCheckpointSha256',
            'sourceBodySha256', 'sourceClassification')}, 'version': R18_NATIVE_IMPORT_VERSION,
            'sourceRunId': self.prior_id, 'sourceRevision': request['revision'],
            'sourceRuntimeFingerprint': state['runtimeFingerprint'], 'sourceJobId': request['jobId'],
            'sourceInputFingerprint': request['inputFingerprint'], 'sourceContentBinding': binding,
            'sourceTextProof': proof}
        _validate_r18_text_proof(SimpleNamespace(request=self.ctx.request), provenance,
            result['body'], result['authorNotes'])
        result['sourceTextProof'] = proof
        return result


    def _r7_body(self, binding, episode, request, state):
        result = self._body(binding, episode, retain_notes=True, unreviewed_only=True,
            writer_session=f'imported-draft-{episode}')
        if result is None:
            return None
        _require(result['sourceClassification'] == 'pending', 'R7 imported pending only')
        pending, _ = self._checkpoint(result['sourceCheckpointKey'])
        origin_key = imported_origin_key(binding, episode)
        origin, origin_sha = self._checkpoint(origin_key)
        _require(origin is not None, 'R7 missing independent text origin')
        labels = pending.get('repairSessions')
        _require(isinstance(labels, list), 'R7 missing repair provenance')
        ledger, ledger_sha = self._checkpoint(_repair_key(binding, episode)) if labels else (None, None)
        models = []
        if labels:
            _require(isinstance(ledger, dict) and isinstance(ledger.get('records'), list), 'R7 missing source repair ledger')
            for record in ledger['records']:
                model, model_sha = self._checkpoint(record['modelKey'])
                saved_session = state.get('sessions', {}).get(record['label'], {})
                access = _repair_access(saved_session, record['label'])
                # Only cited text-repair response/access provenance; never
                # carry a prior session, tool history, image or review state.
                models.append({'key': record['modelKey'], 'model': {k: deepcopy(model[k]) for k in
                    model}, 'sourceCheckpointSha256': model_sha,
                    'session': {'status': 'completed', 'session': record['label'], **access,
                        'result': deepcopy(saved_session.get('result'))}})
        proof = {'classification': 'foreign_text_origin_provenance',
            'request': {k: deepcopy(x) for k, x in request.items() if k != 'workerToken'},
            'state': {k: deepcopy(state[k]) for k in ('runId', 'jobId', 'kind', 'revision', 'inputFingerprint',
                'requestHash', 'runtimeFingerprint', 'runtimeSources', 'runtimeVersion', 'sourceManifestSHA256')},
            'origin': origin, 'originCheckpointSha256': origin_sha, 'repairSessions': deepcopy(labels),
            'repairLedger': ledger, 'repairLedgerCheckpointSha256': ledger_sha, 'repairModels': models}
        provenance = {'version': VERSION, 'sourceRunId': self.prior_id, 'sourceRevision': request['revision'],
            'sourceRuntimeFingerprint': state['runtimeFingerprint'], 'sourceJobId': request['jobId'],
            'sourceInputFingerprint': request['inputFingerprint'], 'sourceContentBinding': binding,
            'sourceTextProof': proof}
        _validate_r7_text_proof(SimpleNamespace(request=self.ctx.request), provenance,
            result['body'], result['authorNotes'])
        result['sourceTextProof'] = proof
        return result

    def _r8_body(self, binding, episode, request, state):
        suffix = v.digest({'binding': binding, 'episode': episode})
        pending, _ = self._checkpoint('pending-body-' + suffix)
        if pending is not None and pending.get('pending') is True:
            # Existing imported text must retain the independently saved
            # R7->R6 origin and any normal source patch provenance.
            return self._r7_body(binding, episode, request, state)
        result = self._body(binding, episode, retain_notes=True, unreviewed_only=True,
            writer_session=R6_AUTHOR_SESSION)
        if result is None:
            return None
        _require(result['sourceClassification'] == 'candidate', 'R8 native candidate only')
        candidate, _ = self._checkpoint(result['sourceCheckpointKey'])
        session = state.get('sessions', {}).get(R6_AUTHOR_SESSION, {})
        access = _repair_access(session, R6_AUTHOR_SESSION)
        proof = {'classification': 'foreign_native_candidate_provenance',
            'request': {k: deepcopy(x) for k, x in request.items() if k != 'workerToken'},
            'state': {k: deepcopy(state[k]) for k in ('runId', 'jobId', 'kind', 'revision', 'inputFingerprint',
                'requestHash', 'runtimeFingerprint', 'runtimeSources', 'runtimeVersion', 'sourceManifestSHA256')},
            'candidate': candidate, 'authorAccess': {'status': 'completed', 'session': R6_AUTHOR_SESSION,
                **access, 'result': deepcopy(session.get('result'))}}
        provenance = {'version': VERSION, 'sourceRunId': self.prior_id, 'sourceRevision': request['revision'],
            'sourceRuntimeFingerprint': state['runtimeFingerprint'], 'sourceJobId': request['jobId'],
            'sourceInputFingerprint': request['inputFingerprint'], 'sourceContentBinding': binding,
            'sourceTextProof': proof}
        _validate_r7_text_proof(SimpleNamespace(request=self.ctx.request), provenance,
            result['body'], result['authorNotes'])
        result['sourceTextProof'] = proof
        return result

    def load(self, episodes, *, mapping=None, rows=(), fresh_mapping=False):
        self._strict_r15_native = self.prior_id in {R15_NATIVE_SOURCE_RUN, R17_NATIVE_SOURCE_RUN, R18_NATIVE_SOURCE_RUN}
        try:
            return self._load(episodes, mapping=mapping, rows=rows, fresh_mapping=fresh_mapping)
        except (DraftImportRejected, v.InvalidOutput, KeyError, TypeError, ValueError, OSError) as error:
            if self._strict_r15_native:
                # Existing workflow catches optional import errors and authors
                # again. This audited source must instead fail closed.
                from workflow import WorkflowBlocked
                raise WorkflowBlocked('Audited R15/R17/R18 unreviewed provenance rejected; no fallback author: ' + str(error)) from error
            raise

    def _load(self, episodes, *, mapping=None, rows=(), fresh_mapping=False):
        self.ctx.require_active()
        self.store.require_job_not_deleted(self.ctx.request['jobId'])
        old_state, state_sha = _json_file(self.prior_dir / 'state.json', self.root)
        old, request_sha = _json_file(self.prior_dir / 'request.json', self.root)
        current_state, _ = _json_file(self.current_dir / 'state.json', self.root)
        current, _ = _json_file(self.current_dir / 'request.json', self.root)
        if old_state.get('runtimeFingerprint') in {R15_NATIVE_SOURCE_RUNTIME, R17_NATIVE_SOURCE_RUNTIME, R18_NATIVE_SOURCE_RUNTIME}:
            self._strict_r15_native = True
        _request_identity(old_state, old, self.prior_id)
        _request_identity(current_state, current, self.current_id)
        _require(current == self.ctx.request, "当前草稿导入请求已改变")
        _require(current['input'].get('resumeFromRunId') == self.prior_id
                 and current['input'].get('previousInputFingerprint') == old['inputFingerprint'], "不是明确指定的直接前序运行")
        _require(not old_state.get('tombstone') and old_state.get('status') in TERMINAL
                 and old_state.get('quiescent') is True, "来源运行未静止或已删除")
        _require(old['revision'] < current['revision'], "来源修订号必须早于当前运行")
        _require(old_state.get('runtimeVersion') == 'codex-outline-v1'
                 and old_state['runtimeFingerprint'] in KNOWN_SOURCE_RUNTIMES, "来源运行时尚未审计，不能导入旧文字")
        if old_state['runtimeFingerprint'] in {DESKTOP_RPCFIX_SOURCE_RUNTIME, R6_AUTO_COMPACT_SOURCE_RUNTIME, R7_DOMAIN_SOURCE_RUNTIME, R8_SOURCE_RUNTIME, R9_SOURCE_RUNTIME, R10_SOURCE_RUNTIME, R11_SOURCE_RUNTIME, R12_SOURCE_RUNTIME}:
            _require(old['kind']==current['kind']=='original','Desktop RPCfix import only supports original outlines')
        _require(old_state['runtimeFingerprint'] != current_state['runtimeFingerprint'], "同版本恢复应使用原有检查点路径")
        input_sha = self._verify_inputs(old, current, producer_runtime=old_state['runtimeFingerprint'])
        binding = self._binding(old, old_state, episodes, mapping, rows, fresh_mapping)
        drafts, diagnostics = [], []
        for episode in episodes:
            self.ctx.require_active()
            try:
                r18 = old_state['runtimeFingerprint'] == R18_NATIVE_SOURCE_RUNTIME
                r17 = old_state['runtimeFingerprint'] == R17_NATIVE_SOURCE_RUNTIME
                r15 = old_state['runtimeFingerprint'] == R15_NATIVE_SOURCE_RUNTIME
                r6 = old_state['runtimeFingerprint'] == R6_AUTO_COMPACT_SOURCE_RUNTIME
                r7 = old_state['runtimeFingerprint'] in {R7_DOMAIN_SOURCE_RUNTIME, R9_SOURCE_RUNTIME, R10_SOURCE_RUNTIME, R11_SOURCE_RUNTIME, R12_SOURCE_RUNTIME}
                r8 = old_state['runtimeFingerprint'] == R8_SOURCE_RUNTIME
                draft = (self._r18_body(binding, episode, old, old_state) if r18 else
                    self._r17_body(binding, episode, old, old_state) if r17 else
                    self._r15_native_body(binding, episode, old, old_state) if r15 else
                    self._r8_body(binding, episode, old, old_state) if r8 else
                    self._r7_body(binding, episode, old, old_state) if r7 else self._body(binding, episode, retain_notes=old_state['runtimeFingerprint'] in {
                    DESKTOP_RPCFIX_SOURCE_RUNTIME, R6_AUTO_COMPACT_SOURCE_RUNTIME}, unreviewed_only=r6,
                    writer_session=R6_AUTHOR_SESSION if r6 else None))
            except (DraftImportRejected, v.InvalidOutput, KeyError, TypeError, ValueError):
                # Never fall through to an older approved body after finding
                # a corrupt newer pending body. This episode is regenerated.
                if self._strict_r15_native:
                    raise
                diagnostics.append({'episode': episode, 'code': 'INVALID_DRAFT_CHECKPOINT'})
                continue
            if draft is not None:
                draft['provenance'] = {key: draft.pop(key) for key in (
                    'sourceCheckpointKey', 'sourceCheckpointSha256', 'sourceBodySha256', 'sourceClassification')}
                draft['provenance'].update(version=(R18_NATIVE_IMPORT_VERSION if r18 else R17_NATIVE_IMPORT_VERSION if r17 else R15_NATIVE_IMPORT_VERSION if r15 else VERSION), sourceRunId=self.prior_id,
                    sourceRevision=old['revision'], sourceRuntimeFingerprint=old_state['runtimeFingerprint'],
                    compatibleInputSha256=input_sha, importedBodySha256=v.digest(draft['body']))
                if old_state['runtimeFingerprint'] in {R18_NATIVE_SOURCE_RUNTIME, R17_NATIVE_SOURCE_RUNTIME, R15_NATIVE_SOURCE_RUNTIME, R6_AUTO_COMPACT_SOURCE_RUNTIME, R7_DOMAIN_SOURCE_RUNTIME, R8_SOURCE_RUNTIME, R9_SOURCE_RUNTIME, R10_SOURCE_RUNTIME, R11_SOURCE_RUNTIME, R12_SOURCE_RUNTIME}:
                    draft['provenance'].update(sourceJobId=old['jobId'], sourceInputFingerprint=old['inputFingerprint'],
                        sourceContentBinding=binding)
                if 'sourceTextProof' in draft:
                    draft['provenance']['sourceTextProof'] = draft.pop('sourceTextProof')
                if 'authorNotes' in draft:
                    draft['provenance'].update(sourceAuthorNotesSha256=v.digest(draft['authorNotes']),
                                              authorNotesClassification='unverified_source_notes')
                drafts.append(draft)
        self.ctx.require_active()
        _, now_state_sha = _json_file(self.prior_dir / 'state.json', self.root)
        _, now_request_sha = _json_file(self.prior_dir / 'request.json', self.root)
        _require(now_state_sha == state_sha and now_request_sha == request_sha, "来源运行在读取期间发生变化")
        result = {'version': VERSION, 'status': 'validated', 'sourceRunId': self.prior_id,
                  'compatibleInputSha256': input_sha, 'drafts': drafts, 'diagnostics': diagnostics}
        if old_state['runtimeFingerprint'] in {R18_NATIVE_SOURCE_RUNTIME, R17_NATIVE_SOURCE_RUNTIME, R15_NATIVE_SOURCE_RUNTIME, R6_AUTO_COMPACT_SOURCE_RUNTIME, R7_DOMAIN_SOURCE_RUNTIME, R8_SOURCE_RUNTIME, R9_SOURCE_RUNTIME, R10_SOURCE_RUNTIME, R11_SOURCE_RUNTIME, R12_SOURCE_RUNTIME}:
            result['sourceRuntimeFingerprint'] = old_state['runtimeFingerprint']
        if self.mapping_comparison is not None:
            result['mappingComparison'] = self.mapping_comparison
        return result
