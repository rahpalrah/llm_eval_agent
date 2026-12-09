// Container Apps Job that runs `python -m app.migrate` (forward-only, idempotent migrations).
param location string = resourceGroup().location
param environmentId string
param identityId string
param registryServer string
param image string
param vaultName string
param jobName string = 'evalplane-prod-migrate'
@description('Seconds before the job replica is killed.')
param replicaTimeout int = 600

var vaultBase = 'https://${vaultName}${environment().suffixes.keyvaultDns}/secrets'

resource job 'Microsoft.App/jobs@2024-03-01' = {
  name: jobName
  location: location
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: { '${identityId}': {} }
  }
  properties: {
    environmentId: environmentId
    configuration: {
      triggerType: 'Manual'
      replicaTimeout: replicaTimeout
      replicaRetryLimit: 0
      manualTriggerConfig: { parallelism: 1, replicaCompletionCount: 1 }
      registries: [{ server: registryServer, identity: identityId }]
      secrets: [
        { name: 'database-url', keyVaultUrl: '${vaultBase}/database-url', identity: identityId }
      ]
    }
    template: {
      containers: [
        {
          name: 'migrate'
          image: image
          command: ['python', '-m', 'app.migrate']
          resources: { cpu: json('0.5'), memory: '1Gi' }
          env: [
            { name: 'DATABASE_URL', secretRef: 'database-url' }
          ]
        }
      ]
    }
  }
}

output jobName string = job.name
