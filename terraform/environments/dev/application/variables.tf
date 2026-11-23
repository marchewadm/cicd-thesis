variable "state_bucket_name" {
  description = "Name of the S3 bucket holding the dev/base.tfstate object."
  type        = string

  validation {
    condition     = length(var.state_bucket_name) >= 3 && length(var.state_bucket_name) <= 63 && can(regex("^[a-z0-9][a-z0-9-]*[a-z0-9]$", var.state_bucket_name))
    error_message = "Use 3 to 63 lowercase letters, digits, or hyphens; start and end with a letter or digit."
  }
}

variable "bootstrap_git_sha" {
  description = "Full source commit SHA used to build the initial image."
  type        = string

  validation {
    condition     = can(regex("^[0-9a-f]{40}$", var.bootstrap_git_sha))
    error_message = "The initial Git SHA must contain 40 lowercase hexadecimal characters."
  }
}

variable "bootstrap_image_digest" {
  description = "ECR digest of the already published initial image."
  type        = string

  validation {
    condition     = can(regex("^sha256:[0-9a-f]{64}$", var.bootstrap_image_digest))
    error_message = "The initial image digest must be a sha256 digest."
  }
}
