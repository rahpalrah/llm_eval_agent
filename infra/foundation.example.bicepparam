// Example production parameters. Copy to foundation.prod.bicepparam (gitignored) and edit.
using 'foundation.bicep'

param prefix = 'evalplane-prod'   // resource-name prefix
param postgresPassword = readEnvironmentVariable('EVALPLANE_PG_PASSWORD')
param postgresSkuName = 'Standard_D2ds_v5'
param postgresSkuTier = 'GeneralPurpose'
param postgresStorageGB = 128
param postgresHighAvailability = 'ZoneRedundant'
param postgresBackupRetentionDays = 35
param postgresGeoRedundantBackup = true
param addressSpace = '10.89.0.0/16'   // pick a range that does not overlap your networks
param appSubnetPrefix = '10.89.0.0/23'
param postgresSubnetPrefix = '10.89.2.0/27'
// Existing Azure OpenAI account the app's identity is granted access to (keyless). Leave empty to use an API key.
param openAiAccountName = '<your-azure-openai-account>'
param openAiResourceGroup = '<its-resource-group>'
param logRetentionDays = 90
