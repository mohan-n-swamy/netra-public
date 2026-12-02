#!/usr/bin/env bash
# IRSA role for Netra on app-ops-cluster: read/write ONLY s3://example-ops-bucket/netra/*.
# Usage: ./deploy/ops-cluster/create-irsa.sh   (default AWS profile, IAM admin)
set -euo pipefail

ACCOUNT="${AWS_ACCOUNT_ID:-000000000000}"
REGION="${AWS_REGION:-ap-south-1}"
CLUSTER="${EKS_CLUSTER:-app-ops-cluster}"
NS="${NAMESPACE:-ops}"
SA="${SERVICE_ACCOUNT:-netra}"
ROLE="${IAM_ROLE_NAME:-netra-irsa}"
BUCKET="${S3_BUCKET:-example-ops-bucket}"
PREFIX="${S3_PREFIX:-netra}"

OIDC_ISSUER=$(aws eks describe-cluster --name "$CLUSTER" --region "$REGION" \
  --query "cluster.identity.oidc.issuer" --output text)
OIDC_HOST="${OIDC_ISSUER#https://}"

TRUST=$(mktemp)
POLICY=$(mktemp)
trap 'rm -f "$TRUST" "$POLICY"' EXIT

cat >"$TRUST" <<EOF
{
  "Version": "2012-10-17",
  "Statement": [{
    "Effect": "Allow",
    "Principal": {"Federated": "arn:aws:iam::${ACCOUNT}:oidc-provider/${OIDC_HOST}"},
    "Action": "sts:AssumeRoleWithWebIdentity",
    "Condition": {"StringEquals": {
      "${OIDC_HOST}:sub": "system:serviceaccount:${NS}:${SA}",
      "${OIDC_HOST}:aud": "sts.amazonaws.com"
    }}
  }]
}
EOF

cat >"$POLICY" <<EOF
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "ObjectsUnderPrefix",
      "Effect": "Allow",
      "Action": ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"],
      "Resource": "arn:aws:s3:::${BUCKET}/${PREFIX}/*"
    },
    {
      "Sid": "ListPrefix",
      "Effect": "Allow",
      "Action": "s3:ListBucket",
      "Resource": "arn:aws:s3:::${BUCKET}",
      "Condition": {"StringLike": {"s3:prefix": ["${PREFIX}/*", "${PREFIX}"]}}
    }
  ]
}
EOF

if aws iam get-role --role-name "$ROLE" >/dev/null 2>&1; then
  aws iam update-assume-role-policy --role-name "$ROLE" --policy-document "file://$TRUST"
  echo "Updated trust on ${ROLE}"
else
  aws iam create-role --role-name "$ROLE" \
    --assume-role-policy-document "file://$TRUST" \
    --description "IRSA for ${NS}/${SA}: s3://${BUCKET}/${PREFIX}/*" >/dev/null
  echo "Created role ${ROLE}"
fi

POLICY_NAME="${ROLE}-s3"
POLICY_ARN="arn:aws:iam::${ACCOUNT}:policy/${POLICY_NAME}"

if aws iam get-policy --policy-arn "$POLICY_ARN" >/dev/null 2>&1; then
  # Managed policies cap at 5 versions; drop the oldest non-default before adding.
  OLD=$(aws iam list-policy-versions --policy-arn "$POLICY_ARN" \
    --query 'Versions[?IsDefaultVersion==`false`].VersionId' --output text)
  COUNT=$(echo "$OLD" | wc -w | tr -d ' ')
  if [ "$COUNT" -ge 4 ]; then
    aws iam delete-policy-version --policy-arn "$POLICY_ARN" \
      --version-id "$(echo "$OLD" | tr '\t' '\n' | sort -V | head -1)"
  fi
  aws iam create-policy-version --policy-arn "$POLICY_ARN" \
    --policy-document "file://$POLICY" --set-as-default >/dev/null
  echo "Updated managed policy ${POLICY_NAME}"
else
  aws iam create-policy --policy-name "$POLICY_NAME" \
    --policy-document "file://$POLICY" \
    --description "s3://${BUCKET}/${PREFIX}/* for ${NS}/${SA}" >/dev/null
  echo "Created managed policy ${POLICY_NAME}"
fi

aws iam attach-role-policy --role-name "$ROLE" --policy-arn "$POLICY_ARN"

echo "Role ARN: arn:aws:iam::${ACCOUNT}:role/${ROLE}"
echo "Policy ARN: ${POLICY_ARN}"
