# env.sh: load the deployed stack's addresses and names into your shell.   Use it as:   source scripts/env.sh
# It reads the stack's OUTPUTS from CloudFormation, so nothing is typed by hand. Run it again after every deploy, and in every new terminal.
# Works in zsh and bash, from any folder (it does not care where it is, or where you are).
#
# It uses the stack Week8StreamStack in us-east-1. To use another, set these BEFORE sourcing:   WEEK8_STACK=...   WEEK8_REGION=...
# It deliberately IGNORES generic variables such as STACK and REGION that other projects may have left in your shell, never changes them, and leaves
# none of its own helpers behind: after it runs, the only new things in your shell are the variables it prints.

_w8_stack="${WEEK8_STACK:-Week8StreamStack}"
_w8_region="${WEEK8_REGION:-us-east-1}"
_w8_loaded=0
export AWS_DEFAULT_REGION="${AWS_DEFAULT_REGION:-$_w8_region}"

_w8_out() { aws cloudformation describe-stacks --stack-name "$_w8_stack" --region "$_w8_region" --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue" --output text; }

# _w8_load NAME OutputKey: export NAME from the stack's output; if the stack has no such output, say so and make sure NAME is not left over from before
_w8_load() {
    local value
    value="$(_w8_out "$2")"
    if [ -z "$value" ] || [ "$value" = "None" ]; then
        echo "  not set: $1 (the stack has no $2 output)"
        unset "$1"
        return 1
    fi
    export "$1=$value"
    _w8_loaded=$((_w8_loaded + 1))
}

echo "loading $_w8_stack ($_w8_region)"
_w8_load EMAIL_API ApiEndpoint
_w8_load EMAIL_TARGET ReplayTarget
_w8_load EMAIL_DASHBOARD DashboardUrl
_w8_load EMAIL_STREAM ClickstreamName
_w8_load MAIL_TABLE MailTableName
_w8_load QUARANTINE_TABLE QuarantineTableName
_w8_load WATERMARK_TABLE WatermarkTableName
_w8_load LATE_QUEUE LateQueueUrl
_w8_load LATE_DLQ LateDlqUrl
_w8_load FAILURES_QUEUE StreamFailuresQueueUrl

# the search index: present only when the stack was deployed with -c search_endpoint=...
if _w8_load OPENSEARCH_URL SearchEndpoint; then
    _w8_load OPENSEARCH_INDEX SearchIndex
    _w8_load INDEX_FAILURES_QUEUE IndexFailuresQueueUrl
    echo "  the search index is ON: $OPENSEARCH_URL, index $OPENSEARCH_INDEX"
else
    unset OPENSEARCH_INDEX INDEX_FAILURES_QUEUE
    echo "  the search index is OFF in this stack (no SearchEndpoint output)"
fi

if [ "$_w8_loaded" -eq 0 ]; then
    echo "  NOTHING was found in the stack $_w8_stack ($_w8_region): wrong stack or region, or it is not deployed. To use another: WEEK8_STACK=... WEEK8_REGION=... before sourcing."
fi

unset -f _w8_out _w8_load
unset _w8_stack _w8_region _w8_loaded
