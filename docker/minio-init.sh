#!/bin/sh
# Creates the uploads bucket and two file-store users. Safe to run on every start.
#   FILE_STORE_ACCESS_KEY       databridge-be: read and write on the bucket
#   FILE_STORE_JOBS_ACCESS_KEY  databridge-jobs: read only
set -e

mc alias set local http://minio:9000 "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD" >/dev/null
mc mb --ignore-existing "local/$FILE_STORE_BUCKET"

cat > /tmp/databridge-rw.json <<EOF
{"Version": "2012-10-17", "Statement": [
  {"Effect": "Allow", "Action": ["s3:ListBucket", "s3:GetBucketLocation", "s3:ListBucketMultipartUploads"], "Resource": ["arn:aws:s3:::$FILE_STORE_BUCKET"]},
  {"Effect": "Allow", "Action": ["s3:GetObject", "s3:PutObject", "s3:DeleteObject", "s3:AbortMultipartUpload", "s3:ListMultipartUploadParts"], "Resource": ["arn:aws:s3:::$FILE_STORE_BUCKET/*"]}]}
EOF
cat > /tmp/databridge-ro.json <<EOF
{"Version": "2012-10-17", "Statement": [
  {"Effect": "Allow", "Action": ["s3:ListBucket", "s3:GetBucketLocation"], "Resource": ["arn:aws:s3:::$FILE_STORE_BUCKET"]},
  {"Effect": "Allow", "Action": ["s3:GetObject"], "Resource": ["arn:aws:s3:::$FILE_STORE_BUCKET/*"]}]}
EOF
mc admin policy create local databridge-uploads-rw /tmp/databridge-rw.json >/dev/null
mc admin policy create local databridge-uploads-ro /tmp/databridge-ro.json >/dev/null

mc admin user add local "$FILE_STORE_ACCESS_KEY" "$FILE_STORE_SECRET_KEY" >/dev/null
mc admin policy attach local databridge-uploads-rw --user "$FILE_STORE_ACCESS_KEY" >/dev/null 2>&1 || true
mc admin user add local "$FILE_STORE_JOBS_ACCESS_KEY" "$FILE_STORE_JOBS_SECRET_KEY" >/dev/null
mc admin policy attach local databridge-uploads-ro --user "$FILE_STORE_JOBS_ACCESS_KEY" >/dev/null 2>&1 || true
echo "file store ready: bucket $FILE_STORE_BUCKET, users $FILE_STORE_ACCESS_KEY (read-write), $FILE_STORE_JOBS_ACCESS_KEY (read-only)"
