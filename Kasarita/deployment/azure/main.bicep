targetScope = 'resourceGroup'

@description('Azure region for the pilot resources.')
param location string = 'southeastasia'

@description('Short environment identifier used to keep pilot resources distinct.')
param environmentName string = 'kasarita-pilot'

@description('Azure region for the static frontend; Static Web Apps is not available in Southeast Asia.')
param staticSiteLocation string = 'eastasia'

@description('Public backend image to deploy, for example ghcr.io/owner/repository-backend:latest.')
param containerImage string

var resourceToken = uniqueString(subscription().id, resourceGroup().id, location, environmentName)
var keyVaultSecretsUserRoleId = '4633458b-17de-408a-b874-0445c86b69e6'

resource identity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: 'azid${resourceToken}'
  location: location
  tags: {
    purpose: 'kasarita-pilot'
  }
}

resource logAnalytics 'Microsoft.OperationalInsights/workspaces@2023-09-01' = {
  name: 'azlog${resourceToken}'
  location: location
  properties: {
    retentionInDays: 30
    features: {
      enableLogAccessUsingOnlyResourcePermissions: true
    }
    sku: {
      name: 'PerGB2018'
    }
  }
  tags: {
    purpose: 'kasarita-pilot'
  }
}

resource keyVault 'Microsoft.KeyVault/vaults@2023-07-01' = {
  name: 'azkv${resourceToken}'
  location: location
  properties: {
    tenantId: tenant().tenantId
    sku: {
      family: 'A'
      name: 'standard'
    }
    enableRbacAuthorization: true
    enableSoftDelete: true
    softDeleteRetentionInDays: 7
    publicNetworkAccess: 'Enabled'
    networkAcls: {
      bypass: 'AzureServices'
      defaultAction: 'Allow'
    }
  }
  tags: {
    purpose: 'kasarita-pilot'
  }
}

resource keyVaultReadAssignment 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(keyVault.id, identity.id, keyVaultSecretsUserRoleId)
  scope: keyVault
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', keyVaultSecretsUserRoleId)
    principalId: identity.properties.principalId
    principalType: 'ServicePrincipal'
  }
}

resource managedEnvironment 'Microsoft.App/managedEnvironments@2024-03-01' = {
  name: 'azenv${resourceToken}'
  location: location
  properties: {
    appLogsConfiguration: {
      destination: 'log-analytics'
      logAnalyticsConfiguration: {
        customerId: logAnalytics.properties.customerId
        sharedKey: logAnalytics.listKeys().primarySharedKey
      }
    }
  }
  tags: {
    purpose: 'kasarita-pilot'
  }
}

resource api 'Microsoft.App/containerApps@2024-03-01' = {
  name: 'azapi${resourceToken}'
  location: location
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: {
      '${identity.id}': {}
    }
  }
  properties: {
    managedEnvironmentId: managedEnvironment.id
    configuration: {
      activeRevisionsMode: 'Single'
      ingress: {
        external: false
        allowInsecure: false
        targetPort: 8000
        transport: 'auto'
        corsPolicy: {
          allowedOrigins: [
            'https://${staticSite.properties.defaultHostname}'
          ]
          allowedMethods: [
            'GET'
            'POST'
            'PATCH'
            'DELETE'
            'OPTIONS'
          ]
          allowedHeaders: [
            'Authorization'
            'Content-Type'
            'apikey'
          ]
          allowCredentials: false
          maxAge: 3600
        }
      }
    }
    template: {
      containers: [
        {
          name: 'api'
          image: containerImage
          resources: {
            cpu: 1
            memory: '2Gi'
          }
          env: [
            {
              name: 'KASARITA_REQUIRE_AUTH'
              value: 'true'
            }
          ]
        }
      ]
      scale: {
        minReplicas: 0
        maxReplicas: 1
        rules: [
          {
            name: 'http-requests'
            http: {
              metadata: {
                concurrentRequests: '20'
              }
            }
          }
        ]
      }
    }
  }
  dependsOn: [
    keyVaultReadAssignment
  ]
  tags: {
    purpose: 'kasarita-pilot'
  }
}

resource staticSite 'Microsoft.Web/staticSites@2022-09-01' = {
  name: 'azswa${resourceToken}1'
  location: staticSiteLocation
  sku: {
    name: 'Free'
    tier: 'Free'
  }
  properties: {}
  tags: {
    purpose: 'kasarita-pilot'
  }
}

output keyVaultName string = keyVault.name
output containerAppName string = api.name
output staticSiteName string = staticSite.name
output staticSiteHostname string = staticSite.properties.defaultHostname
