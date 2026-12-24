"""Strict generated-root entry; the legacy precomputed profile stays read-only."""
from pathlib import Path

import desktop_dense_auto as auto
import desktop_ocr_source as source

PROFILE = 'original-desktop-dense-auto-v1'


def checked(declaration, video, source_root, derived_root):
    source.exact(declaration, 'profile episode path sha256 engineProfileId generatedRoot sourceBinding',
                 'generated declaration')
    source.require(declaration['profile'] == auto.PROFILE and type(declaration['episode']) is int
                   and declaration['episode'] == video['episode']
                   and all(source.sha(declaration[key]) for key in ('sha256','engineProfileId','sourceBinding')),
                   'Generated declaration binding invalid')
    original_root = Path(source_root).resolve(strict=True)
    root = Path(derived_root)
    source.require(not root.is_symlink(), 'Generated coordinator root symlink unsupported')
    root = root.resolve(strict=True)
    source.require(not root.is_relative_to(original_root) and not original_root.is_relative_to(root),
                   'Generated and original roots must be disjoint')
    generated_root = auto.path(root, 'cache')
    source.require(isinstance(declaration['generatedRoot'], str)
                   and str(generated_root) == declaration['generatedRoot'], 'Generated read root mismatch')
    index_path = auto.path(root, f"cache/{declaration['sourceBinding']}/index.json")
    source.require(isinstance(declaration['path'], str) and str(index_path) == declaration['path'],
                   'Generated index path does not bind source cache')
    legacy = {key: declaration[key] for key in ('episode','path','sha256','engineProfileId')}
    return legacy, generated_root


def validate_index(declaration, video, source_root, derived_root, check):
    check()
    legacy, generated_root = checked(declaration,video,source_root,derived_root)
    index_path,index = source._validate_index(legacy,video,source_root,generated_root,check)
    source.require(index['binding'] == declaration['sourceBinding'], 'Generated content cache binding mismatch')
    return index_path,index


def project(declaration, video, source_root, derived_root, run_dir, check):
    # The shared validator checks every source once, before copying evidence.
    check()
    legacy,generated_root = checked(declaration,video,source_root,derived_root)
    work=Path(run_dir).resolve()
    for protected in (Path(source_root).resolve(strict=True),Path(derived_root).resolve(strict=True)):
        source.require(not work.is_relative_to(protected) and not protected.is_relative_to(work),
                       'Generated projection work and protected roots must be disjoint')
    projected=source._project(legacy,video,source_root,generated_root,run_dir,check,
                              expected_binding=declaration['sourceBinding'])
    projected['profile']=PROFILE
    projected['sourceGeneration']={'profile':auto.PROFILE,'sourceBinding':declaration['sourceBinding'],
                                   'generatedRoot':str(generated_root),'automatic':True}
    return projected
