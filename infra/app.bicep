// EvalPlane runtime: api (HTTPS ingress, multiple revisions), worker (no ingress), otel-collector (internal ingress).
targetScope = 'resourceGroup'

param location string = resourceGroup().location
@description('Container Apps environment from foundation.bicep.')
param environmentId string
param identityId string
@description('Client ID of the user-assigned identity; lets azure-identity pick it for keyless Azure OpenAI.')
param identityClientId string
param registryServer string
@description('Immutable image reference with digest, e.g. acr.azurecr.io/evalplane@sha256:...')
param image string
param vaultName string
param appPrefix string = 'evalplane-prod'
@allowed(['dev', 'prod'])
param envName string = 'prod'

@description('Unique per release (e.g. r20261208-abc1234). Becomes the revision name suffix.')
@maxLength(20)
param revisionSuffix string
@description('Revision that keeps 100% of traffic during this deploy. Empty on the very first deploy.')
param previousRevision string = ''

param apiMinReplicas int = 2
param apiMaxReplicas int = 10
param apiConcurrentRequests int = 50
param workerMinReplicas int = 1
param workerMaxReplicas int = 5
param apiCpu string = '0.5'
param apiMemory string = '1Gi'
param workerCpu string = '0.5'
param workerMemory string = '1Gi'
@description('CIDR ranges allowed to reach the API. Empty = open to the internet (auth still required).')
param allowedIpRanges array = []

// Azure OpenAI (existing account). Keyless by default via the managed identity.
param azureOpenAiEndpoint string = ''
param azureOpenAiApiVersion string = '2024-10-21'
param azureOpenAiDefaultDeployment string = ''
@description('Model name behind the deployment (drives reasoning-model request params, e.g. gpt-5.x).')
param azureOpenAiModel string = ''
@description('Requests/minute and tokens/minute quota of the deployment, enforced client-side (cluster-wide via Postgres by default, see AZURE_OPENAI_RATELIMIT_SCOPE). Empty = unlimited.')
param azureOpenAiRpm string = ''
param azureOpenAiTpm string = ''
@description('Embedding deployment used by L2 embedding evaluators (provider default is text-embedding-3-small).')
param azureOpenAiEmbeddingDeployment string = 'text-embedding-3-large'
@description('Judge price as "input,output" USD per 1M tokens, so judge cost is reported. Empty = built-in table by model name.')
param azureOpenAiPricePer1M string = ''
@description('Max seconds a judge call may wait for quota before returning an error result.')
param azureOpenAiMaxWaitS string = '900'
@description('Set true only if secret azure-openai-key exists in Key Vault. Leave false for keyless auth.')
param azureOpenAiKeyEnabled bool = false
@description('Set true once secret otel-ingest-key (an `ingest` API key) exists in Key Vault.')
param otelIngestKeyEnabled bool = false

param targetAllowlist string = ''
param rateLimitPerMin int = 600
@description('Default lifetime in days of new API keys. Empty = keys never expire.')
param keyDefaultTtlDays string = ''

@description('Monthly judge-spend cap in USD applied to newly created projects. Empty = no cap.')
param defaultSpendCapUsd string = ''
@secure()
param appInsightsConnectionString string = ''
param deployCollector bool = true
param collectorImage string = 'otel/opentelemetry-collector-contrib:0.116.1'

var vaultBase = 'https://${vaultName}${environment().suffixes.keyvaultDns}/secrets'
var registries = [{ server: registryServer, identity: identityId }]
var identityBlock = {
  type: 'UserAssigned'
  userAssignedIdentities: { '${identityId}': {} }
}

var coreSecrets = [
  { name: 'database-url', keyVaultUrl: '${vaultBase}/database-url', identity: identityId }
  { name: 'bootstrap-token', keyVaultUrl: '${vaultBase}/bootstrap-token', identity: identityId }
  { name: 'secret-key', keyVaultUrl: '${vaultBase}/secret-key', identity: identityId }
]
var openAiSecrets = azureOpenAiKeyEnabled ? [
  { name: 'azure-openai-key', keyVaultUrl: '${vaultBase}/azure-openai-key', identity: identityId }
] : []
var appInsightsSecrets = empty(appInsightsConnectionString) ? [] : [
  { name: 'appinsights-connection', value: appInsightsConnectionString }
]
var runtimeSecrets = concat(coreSecrets, openAiSecrets, appInsightsSecrets)

var runtimeEnv = concat([
  { name: 'DATABASE_URL', secretRef: 'database-url' }
  { name: 'EVALPLANE_BOOTSTRAP_TOKEN', secretRef: 'bootstrap-token' }
  { name: 'EVALPLANE_SECRET_KEY', secretRef: 'secret-key' }
  { name: 'EVALPLANE_ENV', value: envName }
  { name: 'EVALPLANE_RATE_LIMIT_PER_MIN', value: string(rateLimitPerMin) }
  { name: 'EVALPLANE_KEY_DEFAULT_TTL_DAYS', value: keyDefaultTtlDays }

  { name: 'EVALPLANE_DEFAULT_SPEND_CAP_USD', value: defaultSpendCapUsd }
  { name: 'EVALPLANE_TARGET_ALLOWLIST', value: targetAllowlist }
  { name: 'AZURE_CLIENT_ID', value: identityClientId }
  { name: 'AZURE_OPENAI_ENDPOINT', value: azureOpenAiEndpoint }
  { name: 'AZURE_OPENAI_API_VERSION', value: azureOpenAiApiVersion }
  { name: 'AZURE_OPENAI_DEFAULT_DEPLOYMENT', value: azureOpenAiDefaultDeployment }
  { name: 'AZURE_OPENAI_MODEL', value: azureOpenAiModel }
  { name: 'AZURE_OPENAI_RPM', value: azureOpenAiRpm }
  { name: 'AZURE_OPENAI_TPM', value: azureOpenAiTpm }
  { name: 'AZURE_OPENAI_EMBEDDING_DEPLOYMENT', value: azureOpenAiEmbeddingDeployment }
  { name: 'AZURE_OPENAI_PRICE_PER_1M', value: azureOpenAiPricePer1M }
  { name: 'AZURE_OPENAI_MAX_WAIT_S', value: azureOpenAiMaxWaitS }
], azureOpenAiKeyEnabled ? [
  { name: 'AZURE_OPENAI_API_KEY', secretRef: 'azure-openai-key' }
] : [], empty(appInsightsConnectionString) ? [] : [
  { name: 'APPLICATIONINSIGHTS_CONNECTION_STRING', secretRef: 'appinsights-connection' }
])

resource api 'Microsoft.App/containerApps@2024-03-01' = {
  name: '${appPrefix}-api'
  location: location
  identity: identityBlock
  properties: {
    environmentId: environmentId
    configuration: {
      activeRevisionsMode: 'Multiple'
      maxInactiveRevisions: 5
      ingress: {
        external: true
        targetPort: 8000
        transport: 'auto'
        allowInsecure: false
        traffic: empty(previousRevision) ? [
          { latestRevision: true, weight: 100 }
        ] : [
          { revisionName: previousRevision, weight: 100 }
        ]
        ipSecurityRestrictions: [for (cidr, i) in allowedIpRanges: {
          name: 'allow-${i}'
          action: 'Allow'
          ipAddressRange: cidr
        }]
      }
      registries: registries
      secrets: runtimeSecrets
    }
    template: {
      revisionSuffix: revisionSuffix
      scale: {
        minReplicas: apiMinReplicas
        maxReplicas: apiMaxReplicas
        rules: [
          {
            name: 'http-concurrency'
            http: { metadata: { concurrentRequests: string(apiConcurrentRequests) } }
          }
        ]
      }
      containers: [
        {
          name: 'api'
          image: image
          resources: { cpu: json(apiCpu), memory: apiMemory }
          env: runtimeEnv
          probes: [
            {
              type: 'Startup'
              httpGet: { path: '/health/live', port: 8000 }
              periodSeconds: 5
              failureThreshold: 36
            }
            {
              type: 'Readiness'
              httpGet: { path: '/health/ready', port: 8000 }
              periodSeconds: 10
              timeoutSeconds: 5
              failureThreshold: 3
            }
            {
              type: 'Liveness'
              httpGet: { path: '/health/live', port: 8000 }
              periodSeconds: 15
              timeoutSeconds: 5
              failureThreshold: 3
            }
          ]
        }
      ]
    }
  }
}

// Worker: same image, command override, no ingress. Single revision: it is stateless and idempotent
// (jobs table + SKIP LOCKED), so a rolling replacement is safe.
resource worker 'Microsoft.App/containerApps@2024-03-01' = {
  name: '${appPrefix}-worker'
  location: location
  identity: identityBlock
  properties: {
    environmentId: environmentId
    configuration: {
      activeRevisionsMode: 'Single'
      registries: registries
      secrets: runtimeSecrets
    }
    template: {
      scale: {
        minReplicas: workerMinReplicas
        maxReplicas: workerMaxReplicas
        rules: [
          // Judge calls are network-bound, so CPU stays low while jobs pile up: scale on queue
          // depth (one replica per ready or running job; each replica works one job at a time).
          {
            name: 'job-queue'
            custom: {
              type: 'postgresql'
              metadata: {
                query: 'SELECT count(*) FROM jobs WHERE status = \'running\' OR (status = \'queued\' AND run_after <= now())'
                targetQueryValue: '1'
              }
              auth: [{ secretRef: 'database-url', triggerParameter: 'connection' }]
            }
          }
          {
            name: 'cpu'
            custom: { type: 'cpu', metadata: { type: 'Utilization', value: '70' } }
          }
        ]
      }
      terminationGracePeriodSeconds: 60
      containers: [
        {
          name: 'worker'
          image: image
          command: ['python', '-m', 'app.worker']
          resources: { cpu: json(workerCpu), memory: workerMemory }
          env: runtimeEnv
        }
      ]
    }
  }
}

var collectorSecrets = concat([
  { name: 'collector-config', value: loadTextContent('../otel/collector.yaml') }
], otelIngestKeyEnabled ? [
  { name: 'otel-ingest-key', keyVaultUrl: '${vaultBase}/otel-ingest-key', identity: identityId }
] : [])

// OTel collector: internal ingress (OTLP/HTTP 4318). One replica on purpose: tail_sampling is stateful.
resource collector 'Microsoft.App/containerApps@2024-03-01' = if (deployCollector) {
  name: '${appPrefix}-otel'
  location: location
  identity: identityBlock
  properties: {
    environmentId: environmentId
    configuration: {
      activeRevisionsMode: 'Single'
      ingress: {
        external: false
        targetPort: 4318
        transport: 'http'
        allowInsecure: true // in-environment traffic only; TLS terminates at the app boundary
      }
      registries: registries
      secrets: collectorSecrets
    }
    template: {
      scale: { minReplicas: 1, maxReplicas: 1 }
      volumes: [
        { name: 'config', storageType: 'Secret', secrets: [{ secretRef: 'collector-config', path: 'config.yaml' }] }
      ]
      containers: [
        {
          name: 'otel-collector'
          image: collectorImage
          args: ['--config=/etc/otelcol/config.yaml']
          resources: { cpu: json('0.5'), memory: '1Gi' }
          volumeMounts: [{ volumeName: 'config', mountPath: '/etc/otelcol' }]
          env: concat([
            { name: 'EVALPLANE_OTLP_ENDPOINT', value: 'https://${api.properties.configuration.ingress.fqdn}/v1/otlp' }
          ], otelIngestKeyEnabled ? [
            { name: 'EVALPLANE_INGEST_KEY', secretRef: 'otel-ingest-key' }
          ] : [
            { name: 'EVALPLANE_INGEST_KEY', value: 'unset' }
          ])
          probes: [
            { type: 'Liveness', httpGet: { path: '/', port: 13133 }, periodSeconds: 20 }
            { type: 'Readiness', httpGet: { path: '/', port: 13133 }, periodSeconds: 10 }
          ]
        }
      ]
    }
  }
}

output apiName string = api.name
output workerName string = worker.name
output baseUrl string = 'https://${api.properties.configuration.ingress.fqdn}'
output latestRevisionName string = api.properties.latestRevisionName
output latestRevisionFqdn string = api.properties.latestRevisionFqdn
output collectorInternalFqdn string = deployCollector ? collector!.properties.configuration.ingress.fqdn : ''
