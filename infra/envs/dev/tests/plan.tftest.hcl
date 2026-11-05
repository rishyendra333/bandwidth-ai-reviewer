# Offline plan of the whole environment against a mocked AWS provider (no credentials, no AWS calls):
#   terraform init -backend=false && terraform test
# Catches what `validate` can't: tfvars against variable validations, for_each keys, one agent module per manifest,
# and the broker alias wiring.

mock_provider "aws" {
  mock_data "aws_caller_identity" {
    defaults = {
      account_id = "123456789012"
    }
  }
  mock_data "aws_region" {
    defaults = {
      region = "us-east-1"
      name   = "us-east-1"
    }
  }
  mock_data "aws_partition" {
    defaults = {
      partition = "aws"
    }
  }
  mock_data "aws_availability_zones" {
    defaults = {
      names = ["us-east-1a", "us-east-1b", "us-east-1c"]
    }
  }
  mock_data "aws_iam_policy_document" {
    defaults = {
      json = "{\"Version\":\"2012-10-17\",\"Statement\":[]}"
    }
  }
  mock_resource "aws_lambda_function" {
    defaults = {
      arn     = "arn:aws:lambda:us-east-1:123456789012:function:mock"
      version = "1"
    }
  }
  mock_resource "aws_iam_role" {
    defaults = {
      arn = "arn:aws:iam::123456789012:role/mock"
    }
  }
}

run "plan" {
  command = plan

  assert {
    condition     = length(module.agent) == length(fileset("${path.root}/../../../agents", "*/manifest.yaml"))
    error_message = "Expected one agent module instance per agents/*/manifest.yaml."
  }

  assert {
    condition     = contains(keys(module.agent), "blast-radius")
    error_message = "Agent modules must be keyed by manifest name."
  }

  assert {
    condition     = length(module.github.broker_alias_arns) == 6
    error_message = "Spec 4.2: six broker aliases (dispatcher, events, fetch, progress, post, learner)."
  }
}
