terraform {
  required_version = ">= 1.9"

  required_providers {
    azurerm = {
      source  = "hashicorp/azurerm"
      version = "~> 5.16"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.9"
    }
  }
}

# The subscription comes from ARM_SUBSCRIPTION_ID and the login from `az login`,
# so no account data is written in this folder.
provider "azurerm" {
  features {}

  # Only the service this project uses gets registered in the subscription.
  resource_provider_registrations = "none"
  resource_providers_to_register  = ["Microsoft.App"]
}
