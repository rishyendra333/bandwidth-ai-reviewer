# Network isolation for code-parsing functions (spec 4, 4.1, 10).
#
# A VPC with private subnets in two AZs, no NAT gateway and no internet gateway. The only ways out are:
#   - gateway endpoints for S3 and DynamoDB (route-table entries)
#   - interface endpoints for bedrock-runtime, X-Ray and AppConfig Data (private DNS)
# Every endpoint policy is pinned to this account (aws:PrincipalAccount / aws:ResourceAccount) and, for S3 and
# DynamoDB, to our bucket and table ARNs. Route 53 Resolver DNS Firewall answers only the endpoint names and blocks
# every other lookup, so DNS can't be used as an exfiltration channel.

data "aws_caller_identity" "current" {}
data "aws_region" "current" {}
data "aws_partition" "current" {}

data "aws_availability_zones" "available" {
  #checkov:skip=CKV_AWS_394:Only the first two AZs are used (slice below), so a new AZ never changes the subnet set
  state = "available"
}

locals {
  account_id = data.aws_caller_identity.current.account_id
  region     = data.aws_region.current.region
  partition  = data.aws_partition.current.partition
  prefix     = "bwr-${var.env}"
  azs        = slice(data.aws_availability_zones.available.names, 0, 2)

  interface_services = concat(["bedrock-runtime", "xray"], var.enable_appconfig_endpoint ? ["appconfigdata"] : [])

  # Names the DNS Firewall lets resolve. Everything else gets NXDOMAIN-equivalent (NODATA).
  allowed_domains = concat(
    [for s in local.interface_services : "${s}.${local.region}.amazonaws.com."],
    [
      "s3.${local.region}.amazonaws.com.",
      "*.s3.${local.region}.amazonaws.com.",
      "dynamodb.${local.region}.amazonaws.com.",
    ],
    # boto3 can presign us-east-1 URLs against the legacy global endpoint; those IPs are the us-east-1 S3 prefix list.
    local.region == "us-east-1" ? ["s3.amazonaws.com.", "*.s3.amazonaws.com."] : [],
  )
}

resource "aws_vpc" "this" {
  cidr_block           = var.cidr_block
  enable_dns_support   = true
  enable_dns_hostnames = true
  tags                 = merge(var.tags, { Name = local.prefix })
}

# Lock down the default security group so nothing can use it by accident.
resource "aws_default_security_group" "this" {
  vpc_id = aws_vpc.this.id
  tags   = merge(var.tags, { Name = "${local.prefix}-default-unused" })
}

resource "aws_subnet" "private" {
  count                   = length(local.azs)
  vpc_id                  = aws_vpc.this.id
  availability_zone       = local.azs[count.index]
  cidr_block              = cidrsubnet(var.cidr_block, 4, count.index)
  map_public_ip_on_launch = false
  tags                    = merge(var.tags, { Name = "${local.prefix}-private-${local.azs[count.index]}" })
}

# One route table with no default route: no NAT, no IGW. Gateway endpoints add their prefix-list routes here.
resource "aws_route_table" "private" {
  vpc_id = aws_vpc.this.id
  tags   = merge(var.tags, { Name = "${local.prefix}-private" })
}

resource "aws_route_table_association" "private" {
  count          = length(aws_subnet.private)
  subnet_id      = aws_subnet.private[count.index].id
  route_table_id = aws_route_table.private.id
}

# ---------------------------------------------------------------------------------------------------------------
# Flow logs (rejected and accepted traffic) for audit
# ---------------------------------------------------------------------------------------------------------------

resource "aws_cloudwatch_log_group" "flow" {
  #checkov:skip=CKV_AWS_338:Spec 10 fixes CloudWatch Logs retention at 30 days
  name              = "/bwr/${var.env}/vpc-flow-logs"
  retention_in_days = 30
  kms_key_id        = var.kms_key_arn
  tags              = var.tags
}

data "aws_iam_policy_document" "flow_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["vpc-flow-logs.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account_id]
    }
  }
}

resource "aws_iam_role" "flow" {
  name               = "${local.prefix}-vpc-flow-logs"
  assume_role_policy = data.aws_iam_policy_document.flow_assume.json
  tags               = var.tags
}

data "aws_iam_policy_document" "flow" {
  statement {
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents", "logs:DescribeLogStreams"]
    resources = ["${aws_cloudwatch_log_group.flow.arn}:*"]
  }
}

resource "aws_iam_role_policy" "flow" {
  name   = "flow-logs"
  role   = aws_iam_role.flow.id
  policy = data.aws_iam_policy_document.flow.json
}

resource "aws_flow_log" "this" {
  vpc_id          = aws_vpc.this.id
  traffic_type    = "ALL"
  log_destination = aws_cloudwatch_log_group.flow.arn
  iam_role_arn    = aws_iam_role.flow.arn
  tags            = var.tags
}

# ---------------------------------------------------------------------------------------------------------------
# Security groups
# ---------------------------------------------------------------------------------------------------------------

data "aws_ec2_managed_prefix_list" "s3" {
  name = "com.amazonaws.${local.region}.s3"
}

data "aws_ec2_managed_prefix_list" "dynamodb" {
  name = "com.amazonaws.${local.region}.dynamodb"
}

resource "aws_security_group" "lambda" {
  #checkov:skip=CKV2_AWS_5:Attached to the Prepare, Aggregate, Index and agent Lambdas through module variables (vpc_config), which the graph check can't follow
  name        = "${local.prefix}-lambda"
  description = "Code-parsing Lambdas: no ingress; HTTPS egress only to the VPC endpoints"
  vpc_id      = aws_vpc.this.id
  tags        = merge(var.tags, { Name = "${local.prefix}-lambda" })
}

resource "aws_security_group" "endpoints" {
  name        = "${local.prefix}-endpoints"
  description = "Interface endpoints: HTTPS from the Lambda security group only"
  vpc_id      = aws_vpc.this.id
  tags        = merge(var.tags, { Name = "${local.prefix}-endpoints" })
}

resource "aws_vpc_security_group_egress_rule" "lambda_to_endpoints" {
  security_group_id            = aws_security_group.lambda.id
  description                  = "HTTPS to interface endpoints"
  ip_protocol                  = "tcp"
  from_port                    = 443
  to_port                      = 443
  referenced_security_group_id = aws_security_group.endpoints.id
}

resource "aws_vpc_security_group_egress_rule" "lambda_to_s3" {
  security_group_id = aws_security_group.lambda.id
  description       = "HTTPS to the S3 gateway endpoint"
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
  prefix_list_id    = data.aws_ec2_managed_prefix_list.s3.id
}

resource "aws_vpc_security_group_egress_rule" "lambda_to_dynamodb" {
  security_group_id = aws_security_group.lambda.id
  description       = "HTTPS to the DynamoDB gateway endpoint"
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
  prefix_list_id    = data.aws_ec2_managed_prefix_list.dynamodb.id
}

resource "aws_vpc_security_group_ingress_rule" "endpoints_from_lambda" {
  security_group_id            = aws_security_group.endpoints.id
  description                  = "HTTPS from code-parsing Lambdas"
  ip_protocol                  = "tcp"
  from_port                    = 443
  to_port                      = 443
  referenced_security_group_id = aws_security_group.lambda.id
}

# ---------------------------------------------------------------------------------------------------------------
# Endpoints and their policies
# ---------------------------------------------------------------------------------------------------------------

data "aws_iam_policy_document" "s3_endpoint" {
  statement {
    sid       = "OurBucketsOurAccount"
    actions   = ["s3:GetObject", "s3:PutObject", "s3:ListBucket", "s3:GetObjectVersion", "s3:PutObjectTagging"]
    resources = concat(var.bucket_arns, [for b in var.bucket_arns : "${b}/*"])
    principals {
      type        = "*"
      identifiers = ["*"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:ResourceAccount"
      values   = [local.account_id]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:PrincipalAccount"
      values   = [local.account_id]
    }
  }
}

resource "aws_vpc_endpoint" "s3" {
  vpc_id            = aws_vpc.this.id
  service_name      = "com.amazonaws.${local.region}.s3"
  vpc_endpoint_type = "Gateway"
  route_table_ids   = [aws_route_table.private.id]
  policy            = data.aws_iam_policy_document.s3_endpoint.json
  tags              = merge(var.tags, { Name = "${local.prefix}-s3" })
}

data "aws_iam_policy_document" "dynamodb_endpoint" {
  statement {
    sid = "OurTableOurAccount"
    actions = [
      "dynamodb:GetItem",
      "dynamodb:PutItem",
      "dynamodb:UpdateItem",
      "dynamodb:DeleteItem",
      "dynamodb:Query",
      "dynamodb:Scan",
      "dynamodb:BatchGetItem",
      "dynamodb:BatchWriteItem",
      "dynamodb:ConditionCheckItem",
    ]
    resources = [var.table_arn, "${var.table_arn}/index/*"]
    principals {
      type        = "*"
      identifiers = ["*"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:PrincipalAccount"
      values   = [local.account_id]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:ResourceAccount"
      values   = [local.account_id]
    }
  }
}

resource "aws_vpc_endpoint" "dynamodb" {
  vpc_id            = aws_vpc.this.id
  service_name      = "com.amazonaws.${local.region}.dynamodb"
  vpc_endpoint_type = "Gateway"
  route_table_ids   = [aws_route_table.private.id]
  policy            = data.aws_iam_policy_document.dynamodb_endpoint.json
  tags              = merge(var.tags, { Name = "${local.prefix}-dynamodb" })
}

data "aws_iam_policy_document" "interface_endpoint" {
  for_each = toset(local.interface_services)

  statement {
    sid = "OurAccountOnly"
    actions = lookup({
      "bedrock-runtime" = ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"] # Converse/ConverseStream are authorized as these
      "xray"            = ["xray:PutTraceSegments", "xray:PutTelemetryRecords"]
      "appconfigdata"   = ["appconfig:StartConfigurationSession", "appconfig:GetLatestConfiguration"]
    }, each.value)
    resources = ["*"]
    principals {
      type        = "*"
      identifiers = ["*"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:PrincipalAccount"
      values   = [local.account_id]
    }
    # Bedrock foundation models are owned by AWS, so aws:ResourceAccount is only pinned where the resource is ours.
    dynamic "condition" {
      for_each = each.value == "appconfigdata" ? [1] : []
      content {
        test     = "StringEquals"
        variable = "aws:ResourceAccount"
        values   = [local.account_id]
      }
    }
  }
}

resource "aws_vpc_endpoint" "interface" {
  for_each            = toset(local.interface_services)
  vpc_id              = aws_vpc.this.id
  service_name        = "com.amazonaws.${local.region}.${each.value}"
  vpc_endpoint_type   = "Interface"
  private_dns_enabled = true
  subnet_ids          = aws_subnet.private[*].id
  security_group_ids  = [aws_security_group.endpoints.id]
  policy              = data.aws_iam_policy_document.interface_endpoint[each.value].json
  tags                = merge(var.tags, { Name = "${local.prefix}-${each.value}" })
}

# ---------------------------------------------------------------------------------------------------------------
# Route 53 Resolver DNS Firewall: allow the endpoint names, block everything else
# ---------------------------------------------------------------------------------------------------------------

resource "aws_route53_resolver_firewall_domain_list" "allowed" {
  name    = "${local.prefix}-allowed"
  domains = local.allowed_domains
  tags    = var.tags
}

resource "aws_route53_resolver_firewall_domain_list" "everything" {
  name    = "${local.prefix}-everything"
  domains = ["*."] # AWS stores the wildcard as "*."
  tags    = var.tags
}

resource "aws_route53_resolver_firewall_rule_group" "this" {
  name = "${local.prefix}-egress"
  tags = var.tags
}

resource "aws_route53_resolver_firewall_rule" "allow_endpoints" {
  name                    = "allow-aws-endpoints"
  action                  = "ALLOW"
  firewall_domain_list_id = aws_route53_resolver_firewall_domain_list.allowed.id
  firewall_rule_group_id  = aws_route53_resolver_firewall_rule_group.this.id
  priority                = 100
  # AWS endpoint names answer through CNAMEs to other AWS names (S3 bucket hostnames, for example). Trust the chain
  # behind a name this list allows, instead of checking each hop against the list and blocking the bucket.
  firewall_domain_redirection_action = "TRUST_REDIRECTION_DOMAIN"
}

resource "aws_route53_resolver_firewall_rule" "block_everything" {
  name                    = "block-everything-else"
  action                  = "BLOCK"
  block_response          = "NODATA"
  firewall_domain_list_id = aws_route53_resolver_firewall_domain_list.everything.id
  firewall_rule_group_id  = aws_route53_resolver_firewall_rule_group.this.id
  priority                = 200
}

resource "aws_route53_resolver_firewall_rule_group_association" "this" {
  name                   = "${local.prefix}-egress"
  firewall_rule_group_id = aws_route53_resolver_firewall_rule_group.this.id
  vpc_id                 = aws_vpc.this.id
  priority               = 101
  mutation_protection    = var.env == "prod" ? "ENABLED" : "DISABLED"
  tags                   = var.tags

  depends_on = [
    aws_route53_resolver_firewall_rule.allow_endpoints,
    aws_route53_resolver_firewall_rule.block_everything,
  ]
}

# Fail closed: if the firewall itself is unavailable, block queries rather than let them through.
resource "aws_route53_resolver_firewall_config" "this" {
  resource_id        = aws_vpc.this.id
  firewall_fail_open = "DISABLED"
}
