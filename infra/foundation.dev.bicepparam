using 'foundation.bicep'

param prefix = 'evalplane-dev'
param postgresPassword = readEnvironmentVariable('EVALPLANE_PG_PASSWORD')
param postgresSkuName = 'Standard_B1ms'
param postgresSkuTier = 'Burstable'
param postgresStorageGB = 32
param postgresHighAvailability = 'Disabled'
param postgresBackupRetentionDays = 7
param addressSpace = '10.88.0.0/16'
param appSubnetPrefix = '10.88.0.0/23'
param postgresSubnetPrefix = '10.88.2.0/27'
param openAiAccountName = '' // e.g. 'my-aoai-dev'
param openAiResourceGroup = 'rg-ai-shared'
param logRetentionDays = 30
