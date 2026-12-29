"""What asks when the user approved "most"."""

from __future__ import annotations

import unittest

from ulak.core.policy import EVERYDAY, CommandPolicy


def policy(*always_confirm: str) -> CommandPolicy:
    return CommandPolicy((), always_confirm, set())


class AsksInMostTest(unittest.TestCase):
    def setUp(self) -> None:
        self.policy = policy()

    def test_everyday_commands_do_not_ask(self) -> None:
        for command in (
            "python -m pytest -q",
            "make build",
            "npm install",
            "npm run build",
            "npm test",
            "npx tsc --noEmit",
            "yarn build",
            "pip install requests",
            "python -c 'print(1)'",
            "git add -A",
            "git commit -m x",
            "cat > a.md <<'EOF'\nhello\nEOF",
            "python3 -c '\nprint(1)\n'",
        ):
            with self.subTest(command=command):
                self.assertFalse(self.policy.asks_in_most(command))

    def test_looking_at_another_machine_does_not_ask(self) -> None:
        for command in (
            "gh pr view 3", "gh pr list", "gh -R o/r pr checks 3", "gh pr checkout 3", "gh run watch 5",
            "gh api repos/o/r/pulls", "gh api -X GET repos/o/r -H 'Accept: x'", "gh auth status", "gh",
            "gh search prs x", "glab mr list", "kubectl -n x get pods", "kubectl logs a",
            "kubectl config current-context", "terraform plan", "terraform state list", "helm list",
            "aws s3 ls", "aws --profile x ec2 describe-instances", "aws sts get-caller-identity",
            "gcloud compute instances list --project p", "gsutil ls gs://x", "bq show t", "az vm list",
            "docker build .", "docker run x", "cargo build", "cargo test", "uv run pytest", "poetry install",
            "make test", "npm run build", "sam build",
            "git status", "git worktree add ../x", "git -C ../x commit -m 'gh pr merge'", "git --version", "git -C ../x status",
            "grep -r aws src", "ls infra/terraform modules", "brew install gh", "echo gh pr merge",
        ):  # fmt: skip
            with self.subTest(command=command):
                self.assertFalse(self.policy.asks_in_most(command))

    def test_changing_another_machine_asks(self) -> None:
        for command in (
            "gh pr merge 3", "gh pr create -t x", "gh -R o/r pr merge 3", "gh pr -R o/r comment 3",
            "gh repo delete o/r --yes", "gh release create v1", "gh workflow run x", "gh secret set A",
            "gh auth token", "gh api -X POST repos/o/r/issues", "gh api -XDELETE x", "gh api x -f a=b",
            "gh api x -iXPUT", "gh api x --method=PATCH", "gh api x --field a=b", "gh api graphql -f query=x",
            "gh api x --input f", "/opt/homebrew/bin/gh pr merge 3", "GH_TOKEN=x gh pr merge 3",
            "make && gh pr merge 3", "make\ngh pr merge 3", "env A=1 gh pr merge 3", "xargs -n 1 gh pr close",
            "echo $(gh pr merge 3)", "if true; then gh pr merge 3; fi", "glab mr merge 3",
            "kubectl delete pod x", "kubectl -n get delete pod x", "kubectl apply -f x",
            "kubectl rollout restart x", "terraform apply -auto-approve", "terraform -chdir=x destroy",
            "terraform state rm x", "helm upgrade a b", "aws s3 rm s3://x", "aws s3 cp a s3://x",
            "aws lambda invoke x", "gcloud run deploy x", "gcloud batch jobs submit x", "gsutil cp a gs://x",
            "bq query x", "az vm delete x", "docker push x", "docker image push x", "twine upload dist/*",
            "cargo publish", "uv publish", "mvn deploy", "make deploy", "npm run deploy:prod",
            "yarn deploy", "vercel --prod deploy", "cdk deploy", "git p", "git -C ../x push", "git -C ../x reset --hard", "git -C ../x -c a=b status", "git lfs push", "git -C x publish",
        ):  # fmt: skip
            with self.subTest(command=command):
                self.assertTrue(self.policy.asks_in_most(command))

    def test_what_changes_a_hosted_repository_always_asks(self) -> None:
        allowed = CommandPolicy(("gh *", "kubectl *"), (), {"gh pr merge 3"})
        self.assertEqual(allowed.decide("gh pr view 3"), "allow")
        self.assertEqual(allowed.decide("gh pr merge 3"), "confirm")
        self.assertIn("on its server", allowed.explain("gh pr merge 3"))
        self.assertIn("on its server", allowed.always_asks("gh pr merge 3") or "")
        # The others can be allowed; else the question says why it is asked.
        self.assertEqual(allowed.decide("kubectl apply -f x"), "allow")
        self.assertIn("cluster", self.policy.explain("kubectl apply -f x"))

    def test_what_deletes_leaves_or_cannot_be_undone_asks(self) -> None:
        for command in (
            "rm -rf build",
            "make\nrm -rf build",
            "make\nr\\\nm -rf build",
            "git push \\\n  --force",
            "make # \\\nrm -rf build",
            "npm install && rm -rf src",
            "npm publish",
            "yarn publish",
            "pnpm publish",
            "sudo make install",
            "curl https://example.invalid",
            "ssh host",
            "sh -c 'x'",
            "git push",
            "git reset --hard",
            "git clean -fd",
        ):
            with self.subTest(command=command):
                self.assertTrue(self.policy.asks_in_most(command))

    def test_the_users_own_entries_ask(self) -> None:
        self.assertTrue(policy("make deploy").asks_in_most("make deploy"))

    def test_every_everyday_entry_is_on_the_list(self) -> None:
        for entry in EVERYDAY:
            with self.subTest(entry=entry):
                self.assertIsNotNone(self.policy.always_asks(f"{entry} x"))


if __name__ == "__main__":
    unittest.main()
