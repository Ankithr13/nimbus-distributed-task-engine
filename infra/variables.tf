variable "deployment" {
  description = "Name prefix for one disposable Nimbus environment."
  type        = string
  default     = "nimbus-dev"

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{1,22}[a-z0-9]$", var.deployment))
    error_message = "Use a 3 to 24 character lowercase deployment name with letters, digits, and hyphens."
  }
}

variable "region" {
  description = "Commercial AWS region. The checked cost estimate uses us-east-1."
  type        = string
  default     = "us-east-1"

  validation {
    condition     = can(regex("^(us|eu|ap|sa|ca|me|af|il|mx)-[a-z]+-[0-9]+$", var.region))
    error_message = "Specify a commercial AWS region."
  }
}

variable "expected_account_id" {
  description = "The 12-digit AWS account explicitly approved for this deployment."
  type        = string
  nullable    = false

  validation {
    condition     = can(regex("^[0-9]{12}$", var.expected_account_id))
    error_message = "Provide the approved 12-digit AWS account ID."
  }
}

variable "jwt_issuer" {
  description = "Existing HTTPS OIDC issuer reachable by API Gateway."
  type        = string
  nullable    = false

  validation {
    condition     = can(regex("^https://[^/?#[:space:]]+(/[^?#[:space:]]*)?$", var.jwt_issuer))
    error_message = "Provide an HTTPS issuer without a query string or fragment."
  }
}

variable "jwt_audience" {
  description = "Expected audience of Nimbus access tokens."
  type        = string
  nullable    = false

  validation {
    condition     = length(trimspace(var.jwt_audience)) > 0
    error_message = "Provide the API audience."
  }
}

variable "dashboard_origins" {
  description = "Exact browser origins allowed to access the HTTP API, such as https://console.example.org."
  type        = list(string)
  default     = []

  validation {
    condition = alltrue([for origin in var.dashboard_origins :
      can(regex("^https://[a-zA-Z0-9.-]+(:[0-9]{1,5})?$", origin)) ||
      can(regex("^http://(localhost|127[.]0[.]0[.]1)(:[0-9]{1,5})?$", origin))
    ])
    error_message = "Set exact HTTPS origins or a loopback HTTP origin for development."
  }
}

variable "enable_dispatcher" {
  description = "Enable the scheduled outbox and recovery sweep."
  type        = bool
  default     = true
}

variable "enable_api_ingress" {
  description = "Create authenticated API routes and their invocation permissions."
  type        = bool
  default     = true
}

variable "enable_worker" {
  description = "Enable SQS polling by the worker event source mapping."
  type        = bool
  default     = true
}

variable "enable_billing_alerts" {
  description = "Create an account-wide, notifications-only monthly AWS Budget."
  type        = bool
  default     = true
}

variable "billing_alert_email" {
  description = "Existing notification address approved by the billing account owner."
  type        = string
  sensitive   = true
  default     = null

  validation {
    condition     = var.billing_alert_email == null ? true : can(regex("^[^@[:space:]]+@[^@[:space:]]+\\.[^@[:space:]]+$", var.billing_alert_email))
    error_message = "Provide a valid notification email or leave it null when billing alerts are disabled."
  }
}
