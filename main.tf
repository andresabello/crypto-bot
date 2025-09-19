provider "aws" {
  region = "us-east-1"
}

# DynamoDB table
resource "aws_dynamodb_table" "rules" {
  name         = "crypto_trading_rules"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "rule_id"

  attribute {
    name = "rule_id"
    type = "S"
  }
}

# Secrets Manager
resource "aws_secretsmanager_secret" "coinbase" {
  name = "coinbase/advanced"
}

# SNS
resource "aws_sns_topic" "trades" {
  name = "crypto-trade-events"
}

resource "aws_sns_topic_subscription" "email" {
  topic_arn = aws_sns_topic.trades.arn
  protocol  = "email"
  endpoint  = var.notify_email
}

# IAM Role for Lambda
resource "aws_iam_role" "lambda_role" {
  name = "crypto-trading-role"
  assume_role_policy = jsonencode({
    Version = "2012-10-17",
    Statement = [{
      Effect = "Allow",
      Principal = { Service = "lambda.amazonaws.com" },
      Action = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_role_policy" "lambda_policy" {
  role = aws_iam_role.lambda_role.id
  policy = jsonencode({
    Version = "2012-10-17",
    Statement = [
      { Effect="Allow", Action=["dynamodb:Scan","dynamodb:UpdateItem"], Resource=aws_dynamodb_table.rules.arn },
      { Effect="Allow", Action=["secretsmanager:GetSecretValue"], Resource=aws_secretsmanager_secret.coinbase.arn },
      { Effect="Allow", Action=["sns:Publish"], Resource=aws_sns_topic.trades.arn },
      { Effect="Allow", Action=["logs:CreateLogGroup","logs:CreateLogStream","logs:PutLogEvents"], Resource="*" }
    ]
  })
}

# Lambda function (local zip)
resource "aws_lambda_function" "crypto_bot" {
  function_name = "crypto-trading-bot"
  role          = aws_iam_role.lambda_role.arn
  handler       = "lambda_function.handler"
  runtime       = "python3.11"

  filename      = "${path.module}/lambda.zip"

  environment {
    variables = {
      DDB_TABLE     = aws_dynamodb_table.rules.name
      SECRET_NAME   = aws_secretsmanager_secret.coinbase.name
      SNS_TOPIC_ARN = aws_sns_topic.trades.arn
      API_BASE      = "https://api.coinbase.com"
    }
  }
}

# EventBridge schedule
resource "aws_cloudwatch_event_rule" "every5" {
  name                = "crypto-trading-schedule"
  schedule_expression = "rate(5 minutes)"
}

resource "aws_cloudwatch_event_target" "target" {
  rule      = aws_cloudwatch_event_rule.every5.name
  target_id = "crypto-trading"
  arn       = aws_lambda_function.crypto_bot.arn
}

resource "aws_lambda_permission" "allow_eventbridge" {
  statement_id  = "AllowExecutionFromEventBridge"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.crypto_bot.function_name
  principal     = "events.amazonaws.com"
  source_arn    = aws_cloudwatch_event_rule.every5.arn
}

