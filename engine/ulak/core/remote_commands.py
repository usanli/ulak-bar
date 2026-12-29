"""Commands that change something on another machine: a repository, a cloud, a registry.

Approval "most" lets everyday work run and asks about what leaves the computer.
`git push`, `curl` and `ssh` are on the always-confirm list; this module knows
the programs that do the same through their own words (`gh pr merge`, `kubectl
delete`, `terraform apply`). For each of them it knows the words that only look,
or only change this computer; everything else asks, a word it does not know too.

What a program does that is started some other way (a script, `python -c`) cannot
be seen here.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence

# Words before a program that do not change which program runs.
_BEFORE = frozenset(
    "env time nohup command exec nice timeout xargs do then else if while until ! { ( uv poetry run".split()
)
_ASSIGNMENT = re.compile(r"[A-Za-z_]\w*=")
# Options followed by a value, which is no word of the command.
_VALUED = frozenset(
    "-R --repo --hostname -n --namespace --context --kubeconfig --cluster --server --profile "
    "--region --output -o --project --account --configuration --subscription -g --resource-group "
    "-C -c --git-dir --work-tree --exec-path --kube-context --location --zone".split()
)

_GH_LOOKS = frozenset(
    "view list ls status diff checks watch search help version completion browse "
    # These change this computer only.
    "checkout clone download".split()
)
_KUBECTL_LOOKS = frozenset(
    "get describe logs explain version api-resources api-versions diff top cluster-info events "
    "wait help".split()
)
_TERRAFORM_LOOKS = frozenset(
    "init plan validate fmt show output version providers graph get test help".split()
)
_HELM_LOOKS = frozenset(
    "list ls status get history show template lint search version dependency repo pull create "
    "package env help".split()
)
_CLOUD_LOOKS = frozenset(
    "list ls describe show get-value info version help cat stat du head config-helper".split()
)
_AWS_LOOKS = re.compile(r"(?:get|list|describe|head|batch-get|wait|ls|tail|help)(?:-.*)?$")
_PUBLISHES = frozenset(
    "twine cargo poetry uv hatch flit pdm gem dotnet mvn gradle gradlew mvnw docker podman".split()
)
_PUBLISHING = re.compile(r"(?:publish|push|upload|deploy|release)(?:[:_-].*)?$", re.IGNORECASE)
_SCRIPTS = frozenset("make gmake just task npm yarn pnpm npx".split())
_DEPLOYS = frozenset(
    "fly flyctl vercel netlify heroku serverless sls cdk pulumi sam firebase wrangler".split()
)
_DEPLOY_LOOKS = frozenset(
    "list ls status logs info version help whoami preview diff synth build dev test validate "
    "local init".split()
)
# The commands of git itself that approval "most" leaves alone or that the
# always-confirm list covers. Any other word is an alias or an add-on.
_GIT_WORDS = frozenset(
    "add am annotate apply archive bisect blame branch bundle cat-file check-ignore checkout "
    "cherry cherry-pick clean clone commit commit-tree config count-objects describe diff "
    "diff-files diff-index diff-tree difftool fetch for-each-ref format-patch fsck gc grep "
    "hash-object help init log ls-files ls-remote ls-tree maintenance merge merge-base "
    "mergetool mv name-rev notes pull push range-diff read-tree rebase reflog remote repack "
    "rerere reset restore rev-list rev-parse revert rm shortlog show show-branch show-ref "
    "sparse-checkout stash status submodule subtree switch symbolic-ref tag update-index "
    "update-ref var verify-commit verify-tag version whatchanged worktree write-tree".split()
)


def hosted_change(names: Sequence[set[str]], tokens: Sequence[str]) -> str | None:
    """What `gh` or `glab` changes in the hosted repository, or None. One simple command."""
    at = _program_at(names, tokens, {"gh", "glab"})
    if at is None:
        return None
    rest = tokens[at + 1 :]
    words = _words(rest)
    if not words or words[0] in _GH_LOOKS:
        return None
    if words[0] == "api":
        changes = _api_changes(rest) or "graphql" in words
    else:
        # `gh pr` alone prints its help.
        changes = len(words) > 1 and words[1] not in _GH_LOOKS
    return "can change the repository or the account on its server" if changes else None


def remote_change(names: Sequence[set[str]], tokens: Sequence[str]) -> str | None:
    """Why a command may change something on another machine, or None. One simple command."""
    for programs, asks, reason in _RULES:
        at = _program_at(names, tokens, programs)
        if at is not None and asks(_words(tokens[at + 1 :])):
            return reason
    return None


def _program_at(
    names: Sequence[set[str]], tokens: Sequence[str], programs: set[str] | frozenset[str]
) -> int | None:
    """Where one of `programs` is started; not where it is the argument of another one."""
    behind = False  # a wrapper came before, whose own options and values may follow
    for at, found in enumerate(names):
        if not programs.isdisjoint(found):
            return at
        token = tokens[at]
        if token.lower() in _BEFORE or not _BEFORE.isdisjoint(found):
            behind = True
        elif not (_ASSIGNMENT.match(token) or (behind and re.match(r"[-\d]", token))):
            return None
    return None


def _words(tokens: Sequence[str]) -> list[str]:
    """The words after a program, without its options and their values."""
    words: list[str] = []
    skip = False
    for token in tokens:
        if skip:
            skip = False
        elif token.startswith("-"):
            skip = token in _VALUED
        else:
            words.append(token)
    return words


def _api_changes(tokens: Sequence[str]) -> bool:
    """Whether `gh api` sends something: a method other than GET, or fields."""
    for at, token in enumerate(tokens):
        if token.startswith("--"):
            name, _, value = token.partition("=")
            if name in ("--field", "--raw-field", "--input"):
                return True
            if name == "--method":
                value = value or "".join(tokens[at + 1 : at + 2])
                if value.upper() != "GET":
                    return True
        elif token.startswith("-") and (found := re.search(r"[XfF]", token)):
            if found.group() != "X":
                return True
            value = token[found.end() :].lstrip("=") or "".join(tokens[at + 1 : at + 2])
            if value.upper() != "GET":
                return True
    return False


def _first(looks: frozenset[str]) -> Callable[[list[str]], bool]:
    return lambda words: bool(words) and words[0] not in looks


def _terraform(words: list[str]) -> bool:
    if words[:1] in (["state"], ["workspace"]):
        return words[1:2] not in (["list"], ["show"], ["select"], ["pull"], [])
    return bool(words) and words[0] not in _TERRAFORM_LOOKS


def _kubectl(words: list[str]) -> bool:
    if words[:1] in (["config"], ["rollout"], ["auth"]):
        looks = ("view", "current-context", "get-contexts", "status", "history", "can-i", "whoami")
        return len(words) > 1 and words[1] not in looks
    return bool(words) and words[0] not in _KUBECTL_LOOKS


def _aws(words: list[str]) -> bool:
    if len(words) < 2 or words[0] == "help":
        return False
    return _AWS_LOOKS.match(words[1]) is None


def _cloud(words: list[str]) -> bool:
    # `gcloud compute instances list`: the verb stands after any number of
    # groups, and names may follow it.
    return bool(words) and _CLOUD_LOOKS.isdisjoint(words)


def _publishes(words: list[str]) -> bool:
    return any(_PUBLISHING.match(word) for word in words[:3])


def _git(words: list[str]) -> bool:
    return bool(words) and words[0] not in _GIT_WORDS


_CLOUD = "can change something in the cloud"
_PUBLISH = "publishes or deploys"
_RULES: tuple[tuple[frozenset[str], Callable[[list[str]], bool], str], ...] = (
    (frozenset({"kubectl", "oc"}), _kubectl, "can change the cluster"),
    (frozenset({"terraform", "tofu", "terragrunt"}), _terraform, "can change the infrastructure"),
    (frozenset({"helm"}), _first(_HELM_LOOKS), "can change the cluster"),
    (frozenset({"aws"}), _aws, _CLOUD),
    (frozenset({"gcloud", "az", "gsutil", "bq"}), _cloud, _CLOUD),
    (_DEPLOYS, _first(_DEPLOY_LOOKS), _PUBLISH),
    (_PUBLISHES | _SCRIPTS, _publishes, _PUBLISH),
    (frozenset({"git"}), _git, "is an alias or an add-on of git, which could push"),
)
