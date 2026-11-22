output "state_bucket_name" {
  description = "Name to supply to the dev S3 backends."
  value       = aws_s3_bucket.state.id
}
