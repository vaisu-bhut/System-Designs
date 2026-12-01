STACK=Week8StreamStack
REGION=us-east-1
out() { aws cloudformation describe-stacks --stack-name "$STACK" --region "$REGION" --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue" --output text; }
export EMAIL_API=$(out ApiEndpoint)
export EMAIL_TARGET=$(out ReplayTarget)
export EMAIL_DASHBOARD=$(out DashboardUrl)
export EMAIL_STREAM=$(out ClickstreamName)
export MAIL_TABLE=$(out MailTableName)
export QUARANTINE_TABLE=$(out QuarantineTableName)
export WATERMARK_TABLE=$(out WatermarkTableName)
export LATE_QUEUE=$(out LateQueueUrl)
export LATE_DLQ=$(out LateDlqUrl)
export FAILURES_QUEUE=$(out StreamFailuresQueueUrl)
