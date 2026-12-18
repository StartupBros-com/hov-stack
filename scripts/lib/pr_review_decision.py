"""Review eligibility only. No dispatch, CI, role grants or merge operations."""
import re
import subprocess
import sys
from pathlib import Path
from typing import NamedTuple

# The launcher uses -I. Import only from the installed script tree, never the PR checkout.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import pr_review_peer as peer


class Target(NamedTuple):
    repo: str
    pr: int
    base: str
    head: str


class Reader(NamedTuple):
    family: str
    model: str


class Review(NamedTuple):
    """Adapter-validated evidence. One identity covers one complete set of findings."""
    target: Target
    reader: Reader
    identity: str
    blockers: int = 0
    product_choice: bool = False
    # Only an independent verification of *every* finding can retire that review.
    resolves: frozenset[str] = frozenset()


def decide(target, reviews, *, author, qualified, history_known):
    """Evaluate a snapshot, not the last reply. An unavailable route contributes nothing."""
    if not history_known:
        return 'unknown-history'
    current = set()
    unresolved = set()
    resolved = set()
    for review in reviews:
        if (review.target.repo, review.target.pr) != (target.repo, target.pr):
            continue
        if review.product_choice:
            return 'product-choice'
        if review.blockers:
            unresolved.add(review.identity)
        if (review.target == target and author and author != review.reader.family
                and review.reader in qualified and re.fullmatch('[a-f0-9]{64}', review.identity)):
            current.add(review.identity)
            resolved.update(review.resolves)
    if unresolved - resolved or unresolved & current:
        return 'open-findings'
    return 'eligible' if current else 'needs-review'


INCUMBENT = Reader('gemini', 'pro')


def accepted_review(target, facts):
    """Only consume the shared reader's validated artifact snapshot, never a delivery log."""
    binding = facts['input_binding']
    scope = binding['target']
    repo = binding['repository']
    peer.require(repo['host'] == 'github.com' and scope['pr'] == target.pr and
                 (repo['owner'] + '/' + repo['repo']).lower() == target.repo.lower(), 'different PR')
    counts = facts['open_p0'], facts['open_p1']
    peer.require(all(type(n) is int and n >= 0 for n in counts), 'unknown severity')
    mode = binding['evidence']['mode']
    base = (binding['evidence'].get('proof') or {}).get('base_oid', '')
    reviewed = target._replace(head=scope['head_oid'], base=base)
    verdict = facts['verdict']
    peer.require(verdict in ('SHIP', 'FIX-FIRST', 'NEEDS-DISCUSSION'), 'unknown verdict')
    # A historical acceptance or a scoped read can add blockers but not attest a full read.
    reader = INCUMBENT if mode == 'full-pr' and verdict == 'SHIP' else Reader('', '')
    return Review(reviewed, reader, facts['canonical_identity'], sum(counts), verdict == 'NEEDS-DISCUSSION')


def peer_reviews(home, repo, target, branch):
    ancestors = peer.review_heads(repo, target.base, target.head, first_parent=False)
    fresh = peer.fresh_heads(home, target.repo, branch, ancestors)
    for slot, heads in ((target.pr, ancestors), (0, fresh)):
        for head in heads:
            directory = peer.receipt_dir(home, target.repo, slot, head)
            if slot == 0 or directory.exists() or directory.is_symlink():
                record = peer.load_receipt(directory)
                reviewed = target._replace(head=head, base=record['base'])
                yield peer_review(repo, reviewed, record, slot)


def peer_review(repo, reviewed, record, slot):
    source, reply = record['source'], record['reply']
    identity = peer.digest(record)
    model = record['model']
    reader = Reader(peer.model_family(model), model)
    peer.require(reply['head'] == reviewed.head and reader.family not in record['team'].split(','),
                 'invalid review identity')
    peer.require((source == 'fresh') == (slot == 0), 'wrong review slot')
    # A fix is not an independent full-read grant. Keep its new blockers as well
    # as the old ones until we can prove resolution, never infer it from a trailer.
    if source.startswith(('pro-fix:', 'peer-fix:')):
        peer.require(reply['state'] == 'complete', 'unknown fix review')
        reader = Reader('', '')
    else:
        peer.require(source == 'fresh' or source.startswith(('not-submitted:', 'stock-reply:')), 'unknown peer source')
        request = reviewed._replace(repo=reviewed.repo.lower(), pr=0) if slot == 0 else reviewed
        data = peer.packet(repo, *request, source, historical=True)
        peer.require(record['request'] == peer.digest(data), 'stale peer input')
        if reply['state'] == 'product-choice':
            return Review(reviewed, reader, identity, product_choice=True)
        peer.validate(data, reply)
    count = sum(f['severity'] in peer.BLOCKING_SEVERITIES for f in reply['findings'])
    return Review(reviewed, reader, identity, count)


def shadow(home, repo, target, author, accepted, *, incumbent_valid=False, branch=''):
    reviews = [accepted_review(target, facts) for facts in accepted]
    reviews.extend(peer_reviews(home, repo, target, branch))
    qualified = {INCUMBENT} if incumbent_valid else set()
    result = decide(target, reviews, author=author, qualified=qualified, history_known=True)
    if result == 'needs-review':
        # A counterfactual is diagnostic only: no option, record or model can grant itself authority.
        readers = {r.reader for r in reviews if r.reader.family and r.reader != INCUMBENT}
        if decide(target, reviews, author=author, qualified=readers, history_known=True) == 'eligible':
            return 'needs-review; if qualified: eligible'
    return result


if __name__ == '__main__':
    try:
        runtime, slug, number, base, head, author, incumbent, *topic = sys.argv[1:]
        candidate = Target(slug, int(number), base, head)
        peer.require(len(topic) <= 1 and all(re.fullmatch('[0-9a-f]{40}', oid) for oid in (base, head)),
                     'unknown revision')
        print(shadow(Path(runtime), Path.cwd(), candidate, author, [peer.decode(line) for line in sys.stdin],
                     incumbent_valid=incumbent == 'current', branch=topic[0] if topic else ''))
    except (peer.Blocked, OSError, ValueError, TypeError, KeyError, IndexError, subprocess.SubprocessError):
        print('unknown-history')
