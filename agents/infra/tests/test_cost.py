"""Cost: infra/resource-change from Terraform, CDK and CloudFormation (deterministic, no model needed)."""

from __future__ import annotations

COST = "infra/resource-change"


def cost_findings(res):
    return [f for f in res.findings if f.rule == COST]


def only(res):
    fs = cost_findings(res)
    assert len(fs) == 1, [f.title for f in fs]
    return fs[0]


def _anchored_on_added(bundle_obj, f):
    fd = bundle_obj.ctx.diff[f.file]
    assert f.line in fd.added, (f.line, fd.added)
    for ev in f.evidence:
        path, _, ln = ev.rpartition(":")
        assert bundle_obj.line(path, int(ln)) is not None


DB_BASE = '''resource "aws_db_instance" "main" {
  engine            = "postgres"
  instance_class    = "db.t3.medium"
  allocated_storage = 50
}
'''


def test_instance_class_change(agent, bundle, run):
    b = bundle({"infra/db.tf": DB_BASE}, {"infra/db.tf": DB_BASE.replace("db.t3.medium", "db.t3.large")})
    f = only(run(agent, b))
    assert f.title == "aws_db_instance.main: instance_class db.t3.medium → db.t3.large"
    assert f.severity == "low" and f.deterministic and f.placement == "inline"
    assert f.line == 3
    assert "$" not in f.body
    _anchored_on_added(b, f)


def test_large_instance_jump_and_multi_az_are_medium(agent, bundle, run):
    head = DB_BASE.replace("db.t3.medium", "db.r6g.2xlarge").replace("  allocated_storage = 50\n",
                                                                     "  allocated_storage = 50\n  multi_az = true\n")
    f = only(run(agent, bundle({"infra/db.tf": DB_BASE}, {"infra/db.tf": head})))
    assert f.severity == "medium"
    assert "3 sizes" in f.body and "Multi-AZ" in f.body


def test_lambda_memory_change(agent, bundle, run):
    base = 'resource "aws_lambda_function" "api" {\n  function_name = "api"\n  memory_size = 256\n  timeout = 10\n}\n'
    head = base.replace("memory_size = 256", "memory_size = 1024").replace("timeout = 10", "timeout = 30")
    b = bundle({"lambda.tf": base}, {"lambda.tf": head})
    f = only(run(agent, b))
    assert "memory_size" in f.title and "timeout" in f.title
    assert "`256` → `1024`" in f.body and "`10` → `30`" in f.body
    assert f.line == 3
    _anchored_on_added(b, f)


def test_provisioned_concurrency_added_is_medium(agent, bundle, run):
    base = 'resource "aws_lambda_function" "api" {\n  function_name = "api"\n}\n'
    head = base + ('\nresource "aws_lambda_provisioned_concurrency_config" "api" {\n  function_name = "api"\n'
                   '  provisioned_concurrent_executions = 10\n  qualifier = "live"\n}\n')
    f = only(run(agent, bundle({"main.tf": base}, {"main.tf": head})))
    assert f.severity == "medium" and "provisioned concurrency" in f.body


def test_nat_gateway_added(agent, bundle, run):
    base = 'resource "aws_eip" "nat" {\n  domain = "vpc"\n}\n'
    head = base + '\nresource "aws_nat_gateway" "main" {\n  allocation_id = aws_eip.nat.id\n  subnet_id = "s"\n}\n'
    b = bundle({"net.tf": base}, {"net.tf": head})
    f = only(run(agent, b))
    assert f.severity == "medium"
    assert "NAT gateway" in f.title and "per GB" in f.body and "hour" in f.body
    assert f.line == 5          # the resource header, an added line
    _anchored_on_added(b, f)


def test_resource_removed(agent, bundle, run):
    base = ('resource "aws_instance" "web" {\n  instance_type = "t3.micro"\n}\n\n'
            'resource "aws_instance" "worker" {\n  instance_type = "c5.large"\n}\n')
    head = 'resource "aws_instance" "web" {\n  instance_type = "t3.micro"\n}\n'
    b = bundle({"ec2.tf": base}, {"ec2.tf": head})
    f = only(run(agent, b))
    assert f.title == "Removes aws_instance.worker"
    assert f.severity == "low"
    assert b.line("ec2.tf", f.line) is not None   # anchored on a line that exists at head


def test_scale_up_and_count_change(agent, bundle, run):
    base = ('resource "aws_autoscaling_group" "web" {\n  min_size = 2\n  max_size = 4\n  desired_capacity = 2\n}\n')
    head = base.replace("max_size = 4", "max_size = 20").replace("desired_capacity = 2", "desired_capacity = 6")
    f = only(run(agent, bundle({"asg.tf": base}, {"asg.tf": head})))
    assert f.severity == "medium"
    assert "max_size" in f.title and "desired_capacity" in f.title


def test_many_changes_group_into_one_finding(agent, bundle, run):
    base = "".join(f'resource "aws_instance" "w{i}" {{\n  instance_type = "t3.micro"\n}}\n' for i in range(6))
    head = base.replace("t3.micro", "t3.small")
    f = only(run(agent, bundle({"fleet.tf": base}, {"fleet.tf": head})))
    assert f.title.startswith("6 cost-relevant resource changes")
    assert len(f.body.split()) <= 120


def test_non_billable_resources_are_ignored(agent, bundle, run):
    head = 'resource "aws_iam_role" "r" {\n  name = "r"\n}\n'
    res = run(agent, bundle({"README.md": "x"}, {"iam.tf": head}))
    assert cost_findings(res) == []


def test_unparseable_hcl_is_a_note_not_a_crash(agent, bundle, run):
    good = 'resource "aws_instance" "web" {\n  instance_type = "t3.micro"\n}\n'
    res = run(agent, bundle({"bad.tf": good, "ok.tf": good},
                            {"bad.tf": 'resource "aws_instance" "web" {{{\n', "ok.tf": good.replace("micro", "large")}))
    assert res.status == "ok"
    assert any("Couldn't parse bad.tf" in n for n in res.notes)
    assert [f.file for f in cost_findings(res)] == ["ok.tf"]


def test_module_source_is_parsed_never_fetched(agent, bundle, run):
    """A remote module is compared as data: no network (sockets are disabled) and no terraform subprocess."""
    base = 'module "vpc" {\n  source = "terraform-aws-modules/vpc/aws"\n  version = "5.0.0"\n  single_nat_gateway = true\n}\n'
    head = base.replace("5.0.0", "5.1.0").replace('single_nat_gateway = true', 'single_nat_gateway = true\n  instance_type = "m5.large"')
    res = run(agent, bundle({"vpc.tf": base}, {"vpc.tf": head}))
    assert res.status == "ok", res.detail
    assert any("module.vpc" in n and "aren't fetched" in n for n in res.notes)
    f = only(res)
    assert f.title.startswith("module.vpc: instance_type")


def test_tfvars_change(agent, bundle, run):
    res = run(agent, bundle({"prod.tfvars": 'instance_type = "m5.large"\nname = "x"\n'},
                            {"prod.tfvars": 'instance_type = "m5.4xlarge"\nname = "y"\n'}))
    f = only(res)
    assert f.title == "var.instance_type: m5.large → m5.4xlarge"
    assert f.severity == "medium"


def test_cdk_change(agent, bundle, run):
    base = ("import * as ec2 from 'aws-cdk-lib/aws-ec2';\nimport * as lambda from 'aws-cdk-lib/aws-lambda';\n\n"
            "export class Stack {\n  constructor(scope: any) {\n"
            "    new lambda.Function(this, 'Api', {\n      memorySize: 256,\n      handler: 'index.handler',\n    });\n"
            "  }\n}\n")
    head = base.replace("memorySize: 256", "memorySize: 2048").replace(
        "    });\n  }", "    });\n    new ec2.Vpc(this, 'Net', {\n      natGateways: 2,\n    });\n  }")
    b = bundle({"cdk.json": "{}", "lib/stack.ts": base}, {"lib/stack.ts": head})
    assert agent.applies_to(b.ctx, b).applies
    fs = cost_findings(run(agent, b))
    titles = sorted(f.title for f in fs)
    assert any("Api (lambda.Function): memorySize 256 → 2048" == t for t in titles), titles
    vpc = next(f for f in fs if "Net" in f.title)
    assert vpc.severity == "medium" and "NAT" in vpc.body
    assert all(f.confidence <= 0.8 and f.deterministic for f in fs)
    for f in fs:
        assert f.line in b.ctx.diff["lib/stack.ts"].added


def test_cloudformation_change(agent, bundle, run):
    base = ("AWSTemplateFormatVersion: '2010-09-09'\nResources:\n  Db:\n    Type: AWS::RDS::DBInstance\n"
            "    Properties:\n      DBInstanceClass: db.t3.micro\n      Engine: !Ref Engine\n")
    head = base.replace("db.t3.micro", "db.t3.small")
    f = only(run(agent, bundle({"template.yaml": base}, {"template.yaml": head})))
    assert "DBInstanceClass" in f.title and f.line == 6


def test_judge_can_demote_cost_but_not_drop(agent, bundle, run, judge):
    b = bundle({"infra/db.tf": DB_BASE}, {"infra/db.tf": DB_BASE.replace("db.t3.medium", "db.t3.large")})
    res = run(agent, b, judge(verdict="reject", reason="dev stack"))
    f = only(res)
    assert f.placement == "summary" and f.question
    assert res.demoted == 1
