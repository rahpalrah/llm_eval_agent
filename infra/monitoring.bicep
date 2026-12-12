// Alerts for EvalPlane. Deploy after app.bicep and migration-job.bicep.
targetScope = 'resourceGroup'

param location string = resourceGroup().location
param appPrefix string = 'evalplane-prod'
param apiName string = '${appPrefix}-api'
param workerName string = '${appPrefix}-worker'
param jobName string = '${appPrefix}-migrate'
param postgresName string
param logAnalyticsId string
param appInsightsId string
@description('Email for the action group. Empty = alerts are created without notifications.')
param alertEmail string = ''
param existingActionGroupId string = ''

param serverErrorCount5m int = 10
@description('p95 request duration threshold (ms), evaluated over 15 minutes from Application Insights.')
param p95LatencyMs int = 3000
param postgresCpuPercent int = 80
param postgresStoragePercent int = 85
param restartCount int = 3

resource group 'Microsoft.Insights/actionGroups@2023-01-01' = if (empty(existingActionGroupId) && !empty(alertEmail)) {
  name: '${appPrefix}-alerts'
  location: 'global'
  properties: {
    groupShortName: take(replace(appPrefix, '-', ''), 12)
    enabled: true
    emailReceivers: [
      { name: 'oncall', emailAddress: alertEmail, useCommonAlertSchema: true }
    ]
  }
}

var actionGroupId = !empty(existingActionGroupId) ? existingActionGroupId : (!empty(alertEmail) ? group.id : '')
var actions = empty(actionGroupId) ? [] : [{ actionGroupId: actionGroupId }]

resource api 'Microsoft.App/containerApps@2024-03-01' existing = {
  name: apiName
}

resource worker 'Microsoft.App/containerApps@2024-03-01' existing = {
  name: workerName
}

resource postgres 'Microsoft.DBforPostgreSQL/flexibleServers@2024-08-01' existing = {
  name: postgresName
}

var metricRules = [
  {
    name: '${appPrefix}-api-5xx'
    description: 'EvalPlane API returned 5xx responses (count over 5 minutes).'
    scope: api.id
    namespace: 'Microsoft.App/containerapps'
    metric: 'Requests'
    aggregation: 'Total'
    operator: 'GreaterThanOrEqual'
    threshold: serverErrorCount5m
    severity: 1
    dimensions: [{ name: 'statusCodeCategory', operator: 'Include', values: ['5xx'] }]
  }
  {
    name: '${appPrefix}-api-restarts'
    description: 'EvalPlane API containers are restarting.'
    scope: api.id
    namespace: 'Microsoft.App/containerapps'
    metric: 'RestartCount'
    aggregation: 'Total'
    operator: 'GreaterThanOrEqual'
    threshold: restartCount
    severity: 2
    dimensions: []
  }
  {
    name: '${appPrefix}-worker-restarts'
    description: 'EvalPlane worker containers are restarting (runs and calibrations stall).'
    scope: worker.id
    namespace: 'Microsoft.App/containerapps'
    metric: 'RestartCount'
    aggregation: 'Total'
    operator: 'GreaterThanOrEqual'
    threshold: restartCount
    severity: 2
    dimensions: []
  }
  {
    name: '${appPrefix}-pg-cpu'
    description: 'Postgres CPU is sustained above threshold.'
    scope: postgres.id
    namespace: 'Microsoft.DBforPostgreSQL/flexibleServers'
    metric: 'cpu_percent'
    aggregation: 'Average'
    operator: 'GreaterThan'
    threshold: postgresCpuPercent
    severity: 2
    dimensions: []
  }
  {
    name: '${appPrefix}-pg-storage'
    description: 'Postgres storage is nearly full (autoGrow is on, but investigate growth).'
    scope: postgres.id
    namespace: 'Microsoft.DBforPostgreSQL/flexibleServers'
    metric: 'storage_percent'
    aggregation: 'Maximum'
    operator: 'GreaterThan'
    threshold: postgresStoragePercent
    severity: 2
    dimensions: []
  }
]

resource metricAlerts 'Microsoft.Insights/metricAlerts@2018-03-01' = [for rule in metricRules: {
  name: rule.name
  location: 'global'
  properties: {
    description: rule.description
    enabled: true
    autoMitigate: true
    evaluationFrequency: 'PT1M'
    windowSize: 'PT5M'
    severity: rule.severity
    scopes: [rule.scope]
    criteria: {
      'odata.type': 'Microsoft.Azure.Monitor.SingleResourceMultipleMetricCriteria'
      allOf: [
        {
          name: 'criterion'
          criterionType: 'StaticThresholdCriterion'
          metricNamespace: rule.namespace
          metricName: rule.metric
          timeAggregation: rule.aggregation
          operator: rule.operator
          threshold: rule.threshold
          dimensions: rule.dimensions
        }
      ]
    }
    actions: actions
  }
}]

// p95 latency: Container Apps has no latency platform metric, so query request telemetry in
// Application Insights (the API exports it when APPLICATIONINSIGHTS_CONNECTION_STRING is set).
resource p95Alert 'Microsoft.Insights/scheduledQueryRules@2023-03-15-preview' = {
  name: '${appPrefix}-api-p95-latency'
  location: location
  properties: {
    displayName: '${appPrefix} API p95 latency'
    description: 'p95 request duration above ${p95LatencyMs} ms over 15 minutes.'
    enabled: true
    severity: 2
    evaluationFrequency: 'PT5M'
    windowSize: 'PT15M'
    scopes: [appInsightsId]
    criteria: {
      allOf: [
        {
          query: 'requests | where url !has "/health/" | summarize p95 = percentile(duration, 95), n = count()\n| where n > 20'
          timeAggregation: 'Maximum'
          metricMeasureColumn: 'p95'
          operator: 'GreaterThan'
          threshold: p95LatencyMs
          failingPeriods: { numberOfEvaluationPeriods: 1, minFailingPeriodsToAlert: 1 }
        }
      ]
    }
    autoMitigate: true
    actions: { actionGroups: empty(actionGroupId) ? [] : [actionGroupId] }
  }
}

// Failed migration / job executions (best effort over the legacy ContainerAppSystemLogs_CL table).
resource jobFailureAlert 'Microsoft.Insights/scheduledQueryRules@2023-03-15-preview' = {
  name: '${appPrefix}-job-failures'
  location: location
  properties: {
    displayName: '${appPrefix} job failures'
    description: 'The migration job (or another Container Apps job) reported a failed execution.'
    enabled: true
    severity: 1
    evaluationFrequency: 'PT5M'
    windowSize: 'PT15M'
    scopes: [logAnalyticsId]
    criteria: {
      allOf: [
        {
          // column_ifexists: legacy _CL columns exist only after the first matching row is ingested.
          query: 'ContainerAppSystemLogs_CL | where TimeGenerated > ago(15m) | extend job = column_ifexists("ContainerJobName_s", ""), msg = column_ifexists("Log_s", ""), reason = column_ifexists("Reason_s", "") | where job == "${jobName}" or msg has "${jobName}" | where reason in ("BackoffLimitExceeded", "DeadlineExceeded", "ContainerTerminated") or msg has_any ("Failed", "failed", "Error")'
          timeAggregation: 'Count'
          operator: 'GreaterThan'
          threshold: 0
          failingPeriods: { numberOfEvaluationPeriods: 1, minFailingPeriodsToAlert: 1 }
        }
      ]
    }
    autoMitigate: false
    actions: { actionGroups: empty(actionGroupId) ? [] : [actionGroupId] }
  }
}

// A project reached its monthly spending cap (API and worker log `spend_cap_exceeded project=...`
// whenever a request, run, calibration or online evaluation is refused for it).
resource spendCapAlert 'Microsoft.Insights/scheduledQueryRules@2023-03-15-preview' = {
  name: '${appPrefix}-spend-cap-reached'
  location: location
  properties: {
    displayName: '${appPrefix} project reached its spending cap'
    description: 'A project hit its monthly spending cap and work for it is being refused (402 spend_cap_exceeded).'
    enabled: true
    severity: 3
    evaluationFrequency: 'PT15M'
    windowSize: 'PT15M'
    scopes: [logAnalyticsId]
    criteria: {
      allOf: [
        {
          query: 'ContainerAppConsoleLogs_CL | where TimeGenerated > ago(15m) | extend app = column_ifexists("ContainerAppName_s", ""), msg = column_ifexists("Log_s", "") | where app in ("${apiName}", "${workerName}") and msg has "spend_cap_exceeded"'
          timeAggregation: 'Count'
          operator: 'GreaterThan'
          threshold: 0
          failingPeriods: { numberOfEvaluationPeriods: 1, minFailingPeriodsToAlert: 1 }
        }
      ]
    }
    autoMitigate: true
    actions: { actionGroups: empty(actionGroupId) ? [] : [actionGroupId] }
  }
}

output actionGroupId string = actionGroupId
