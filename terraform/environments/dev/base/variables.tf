variable "alb_allowed_cidrs" {
  description = "Public IPv4 addresses allowed to access the ALB over HTTP."
  type        = list(string)

  validation {
    condition = length(var.alb_allowed_cidrs) > 0 && alltrue([
      for cidr in var.alb_allowed_cidrs :
      can(cidrnetmask(cidr)) &&
      try(split("/", cidr)[1], "") == "32" &&
      try(cidrhost(cidr, 0), "") == try(split("/", cidr)[0], "")
    ])
    error_message = "Provide at least one valid IPv4 address with an exact /32 prefix."
  }
}
