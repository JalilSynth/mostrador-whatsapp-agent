# These tests use fake providers, so they need no Azure account.
mock_provider "azurerm" {
  mock_resource "azurerm_container_app_environment" {
    defaults = {
      id = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg/providers/Microsoft.App/managedEnvironments/cae"
    }
  }
}

mock_provider "random" {}

run "idle_demo_is_free" {
  command = plan

  assert {
    condition     = azurerm_container_app.this.template[0].min_replicas == 0
    error_message = "The app must scale to zero."
  }

  assert {
    condition     = azurerm_container_app.this.template[0].container[0].cpu == 0.25
    error_message = "The app must use the smallest size."
  }
}

run "only_the_phone_is_public" {
  command = plan

  assert {
    condition     = azurerm_container_app.this.ingress[0].target_port == 9000
    error_message = "The public port must be the phone simulator, not the agent."
  }
}

run "no_default_secrets" {
  command = apply

  assert {
    condition     = length(azurerm_container_app.this.secret) == 4
    error_message = "All four secrets must be set."
  }
}

run "second_replica_is_rejected" {
  command = plan

  variables {
    max_replicas = 2
  }

  expect_failures = [var.max_replicas]
}
