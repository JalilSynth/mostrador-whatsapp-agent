output "phone_url" {
  description = "Phone simulator, open it in a browser."
  value       = "https://${azurerm_container_app.this.ingress[0].fqdn}"
}

output "resource_group" {
  description = "Group that holds everything. If it is gone, nothing is left running."
  value       = azurerm_resource_group.this.name
}
