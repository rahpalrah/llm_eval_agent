using 'foundation.bicep'

param prefix = 'evalplane-prod'
param postgresPassword = readEnvironmentVariable('EVALPLANE_PG_PASSWORD')
param postgresSkuName = 'Standard_D2ds_v5'
param postgresSkuTier = 'GeneralPurpose'
param postgresStorageGB = 128
param postgresHighAvailability = 'ZoneRedundant'
param postgresBackupRetentionDays = 35
param postgresGeoRedundantBackup = true
param addressSpace = '10.89.0.0/16'
param appSubnetPrefix = '10.89.0.0/23'
param postgresSubnetPrefix = '10.89.2.0/27'
param openAiAccountName = 'lavelle-openai-b8fe7c1a'
param openAiResourceGroup = 'lavelle-bid-review-rg'
param logRetentionDays = 90
