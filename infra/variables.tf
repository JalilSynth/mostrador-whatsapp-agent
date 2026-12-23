variable "name" {
  description = "Short name used in every resource."
  type        = string
  default     = "mostrador"
}

variable "location" {
  description = "Azure region. Student subscriptions only accept a few of them."
  type        = string
  default     = "centralus"
}

variable "image" {
  description = "Public container image to run."
  type        = string
  default     = "ghcr.io/jalilsynth/mostrador-whatsapp-agent:demo"
}

variable "max_replicas" {
  description = "Upper limit of copies. SQLite lives inside the container, so more than one would split the data."
  type        = number
  default     = 1

  validation {
    condition     = var.max_replicas == 1
    error_message = "Keep max_replicas at 1 until the database moves out of the container."
  }
}
