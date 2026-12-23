locals {
  tags = {
    project    = var.name
    managed_by = "terraform"
  }

  # Environment variable of the app => name of the secret that holds it.
  secrets = {
    MOSTRADOR_ACCESS_TOKEN = "access-token"
    MOSTRADOR_APP_SECRET   = "app-secret"
    MOSTRADOR_VERIFY_TOKEN = "verify-token"
    MOSTRADOR_ADMIN_TOKEN  = "admin-token"
  }
}

resource "azurerm_resource_group" "this" {
  name     = "rg-${var.name}-demo"
  location = var.location
  tags     = local.tags
}

# Generated here so the public demo never runs with the default secrets of the repo.
# Their values end up in the state file, which is why the state is never committed.
resource "random_password" "secret" {
  for_each = local.secrets

  length  = 40
  special = false
}

resource "azurerm_container_app_environment" "this" {
  name                = "cae-${var.name}"
  location            = azurerm_resource_group.this.location
  resource_group_name = azurerm_resource_group.this.name
  tags                = local.tags
}

resource "azurerm_container_app" "this" {
  name                         = "ca-${var.name}"
  container_app_environment_id = azurerm_container_app_environment.this.id
  resource_group_name          = azurerm_resource_group.this.name
  revision_mode                = "Single"
  tags                         = local.tags

  dynamic "secret" {
    for_each = local.secrets
    content {
      name  = secret.value
      value = random_password.secret[secret.key].result
    }
  }

  template {
    # Zero copies when nobody is using it, so an idle demo costs nothing.
    min_replicas = 0
    max_replicas = var.max_replicas

    container {
      name   = "mostrador"
      image  = var.image
      cpu    = 0.25
      memory = "0.5Gi"

      env {
        name  = "MOSTRADOR_BRAIN"
        value = "rules"
      }

      dynamic "env" {
        for_each = local.secrets
        content {
          name        = env.key
          secret_name = env.value
        }
      }

      # The phone only opens to the public once the agent behind it answers.
      readiness_probe {
        transport = "HTTP"
        port      = 8000
        path      = "/healthz"
      }
    }
  }

  # Only the phone simulator is public. The webhook and the console stay inside the container.
  ingress {
    external_enabled = true
    target_port      = 9000

    traffic_weight {
      latest_revision = true
      percentage      = 100
    }
  }
}
