// EvalPlane foundation: observability, registry, identity, Key Vault, network, Postgres, Container Apps env.
targetScope = 'resourceGroup'

param location string = resourceGroup().location
@description('Resource name prefix, e.g. evalplane-prod.')
@minLength(3)
@maxLength(24)
param prefix string = 'evalplane-prod'
@secure()
@description('Postgres admin password. Also written to Key Vault inside the runtime database-url secret.')
param postgresPassword string
param postgresAdmin string = 'evalplaneadmin'
param databaseName string = 'evalplane'
param addressSpace string = '10.88.0.0/16'
param appSubnetPrefix string = '10.88.0.0/23'
param postgresSubnetPrefix string = '10.88.2.0/27'

@description('Postgres compute. Burstable for dev, GeneralPurpose (required for HA) for prod.')
param postgresSkuName string = 'Standard_D2ds_v5'
@allowed(['Burstable', 'GeneralPurpose', 'MemoryOptimized'])
param postgresSkuTier string = 'GeneralPurpose'
param postgresStorageGB int = 64
@allowed(['Disabled', 'ZoneRedundant', 'SameZone'])
@description('ZoneRedundant needs a region with availability zones and a GeneralPurpose/MemoryOptimized SKU.')
param postgresHighAvailability string = 'Disabled'
param postgresBackupRetentionDays int = 14
@description('Geo-redundant backups (DR across paired region). Can only be set at creation.')
param postgresGeoRedundantBackup bool = false

@description('Name of an EXISTING Azure OpenAI / Foundry account. Empty = skip the role assignment (use another provider or a key).')
param openAiAccountName string = ''
param openAiResourceGroup string = resourceGroup().name

param logRetentionDays int = 30
param acrSku string = 'Standard'

var suffix = uniqueString(resourceGroup().id)
var acrName = take('acr${replace(prefix, '-', '')}${suffix}', 50)
var vaultName = take('kv-${replace(prefix, 'evalplane-', 'ep-')}-${suffix}', 24)

// Built-in role definition IDs.
var roleAcrPull = '7f951dda-4ed3-4680-a7ca-43fe172d538d'
var roleKeyVaultSecretsUser = '4633458b-17de-408a-b874-0445c86b69e6'
var roleOpenAiUser = '5e0bd9bd-7b93-4f28-af87-19fc36ad61bd' // Cognitive Services OpenAI User

resource workspace 'Microsoft.OperationalInsights/workspaces@2023-09-01' = {
  name: '${prefix}-logs'
  location: location
  properties: {
    sku: { name: 'PerGB2018' }
    retentionInDays: logRetentionDays
  }
}

resource appInsights 'Microsoft.Insights/components@2020-02-02' = {
  name: '${prefix}-ai'
  location: location
  kind: 'web'
  properties: {
    Application_Type: 'web'
    WorkspaceResourceId: workspace.id
  }
}

resource registry 'Microsoft.ContainerRegistry/registries@2023-07-01' = {
  name: acrName
  location: location
  sku: { name: acrSku }
  properties: {
    adminUserEnabled: false
  }
}

resource identity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: '${prefix}-runtime'
  location: location
}

resource vault 'Microsoft.KeyVault/vaults@2023-07-01' = {
  name: vaultName
  location: location
  properties: {
    tenantId: tenant().tenantId
    sku: { family: 'A', name: 'standard' }
    enableRbacAuthorization: true
    enablePurgeProtection: true
    softDeleteRetentionInDays: 90
  }
}

resource acrPull 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(registry.id, identity.id, roleAcrPull)
  scope: registry
  properties: {
    principalId: identity.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roleAcrPull)
  }
}

resource kvSecretsUser 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(vault.id, identity.id, roleKeyVaultSecretsUser)
  scope: vault
  properties: {
    principalId: identity.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roleKeyVaultSecretsUser)
  }
}

// Keyless Azure OpenAI: the runtime identity may call the existing account (possibly in another RG).
module openAiRole 'modules/openai-role.bicep' = if (!empty(openAiAccountName)) {
  name: 'openai-role'
  scope: resourceGroup(openAiResourceGroup)
  params: {
    accountName: openAiAccountName
    principalId: identity.properties.principalId
    roleDefinitionId: roleOpenAiUser
  }
}

resource network 'Microsoft.Network/virtualNetworks@2024-05-01' = {
  name: '${prefix}-vnet'
  location: location
  properties: {
    addressSpace: { addressPrefixes: [addressSpace] }
  }
}

resource appSubnet 'Microsoft.Network/virtualNetworks/subnets@2024-05-01' = {
  parent: network
  name: 'container-apps'
  properties: {
    addressPrefix: appSubnetPrefix
    delegations: [
      { name: 'container-apps', properties: { serviceName: 'Microsoft.App/environments' } }
    ]
  }
}

resource postgresSubnet 'Microsoft.Network/virtualNetworks/subnets@2024-05-01' = {
  parent: network
  name: 'postgres'
  dependsOn: [appSubnet] // subnet writes on one VNet must be serialized
  properties: {
    addressPrefix: postgresSubnetPrefix
    delegations: [
      { name: 'postgres', properties: { serviceName: 'Microsoft.DBforPostgreSQL/flexibleServers' } }
    ]
  }
}

resource dns 'Microsoft.Network/privateDnsZones@2024-06-01' = {
  name: '${prefix}.postgres.database.azure.com'
  location: 'global'
}

resource dnsLink 'Microsoft.Network/privateDnsZones/virtualNetworkLinks@2024-06-01' = {
  parent: dns
  name: 'postgres-network'
  location: 'global'
  properties: {
    registrationEnabled: false
    virtualNetwork: { id: network.id }
  }
}

resource postgres 'Microsoft.DBforPostgreSQL/flexibleServers@2024-08-01' = {
  name: '${prefix}-${suffix}'
  location: location
  sku: { name: postgresSkuName, tier: postgresSkuTier }
  dependsOn: [dnsLink]
  properties: {
    version: '16'
    administratorLogin: postgresAdmin
    administratorLoginPassword: postgresPassword
    storage: { storageSizeGB: postgresStorageGB, autoGrow: 'Enabled' }
    backup: {
      backupRetentionDays: postgresBackupRetentionDays
      geoRedundantBackup: postgresGeoRedundantBackup ? 'Enabled' : 'Disabled'
    }
    highAvailability: { mode: postgresHighAvailability }
    network: {
      delegatedSubnetResourceId: postgresSubnet.id
      privateDnsZoneArmResourceId: dns.id
      publicNetworkAccess: 'Disabled'
    }
  }
}

resource database 'Microsoft.DBforPostgreSQL/flexibleServers/databases@2024-08-01' = {
  parent: postgres
  name: databaseName
  properties: { charset: 'UTF8', collation: 'en_US.utf8' }
}

resource extensions 'Microsoft.DBforPostgreSQL/flexibleServers/configurations@2024-08-01' = {
  parent: postgres
  name: 'azure.extensions'
  dependsOn: [database]
  properties: { value: 'PGCRYPTO,PG_TRGM,BTREE_GIN', source: 'user-override' }
}

resource environment 'Microsoft.App/managedEnvironments@2024-03-01' = {
  name: '${prefix}-env'
  location: location
  dependsOn: [postgresSubnet]
  properties: {
    vnetConfiguration: {
      infrastructureSubnetId: appSubnet.id
      internal: false
    }
    workloadProfiles: [
      { name: 'Consumption', workloadProfileType: 'Consumption' }
    ]
    appLogsConfiguration: {
      destination: 'log-analytics'
      logAnalyticsConfiguration: {
        customerId: workspace.properties.customerId
        sharedKey: workspace.listKeys().primarySharedKey
      }
    }
  }
}

// Runtime connection string, composed here so no human handles the password after bootstrap.
resource databaseUrl 'Microsoft.KeyVault/vaults/secrets@2023-07-01' = {
  parent: vault
  name: 'database-url'
  properties: {
    value: 'postgresql://${postgresAdmin}:${uriComponent(postgresPassword)}@${postgres.properties.fullyQualifiedDomainName}:5432/${databaseName}?sslmode=require'
  }
}

output environmentId string = environment.id
output environmentName string = environment.name
output identityId string = identity.id
output identityClientId string = identity.properties.clientId
output identityPrincipalId string = identity.properties.principalId
output vaultName string = vault.name
output registryName string = registry.name
output registryLoginServer string = registry.properties.loginServer
output postgresName string = postgres.name
output postgresHost string = postgres.properties.fullyQualifiedDomainName
output databaseName string = database.name
output logAnalyticsId string = workspace.id
output appInsightsConnectionString string = appInsights.properties.ConnectionString
output appInsightsId string = appInsights.id
