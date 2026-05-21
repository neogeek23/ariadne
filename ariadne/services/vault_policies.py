"""Vault role and policy definitions used by Ariadne Vault reconciliation."""

from __future__ import annotations

K8S_ROLES: list[dict[str, str]] = [
    {
        "role": "outline",
        "namespace": "outline",
        "service_accounts": "outline-vault",
        "read_paths": "outline/* shared/postmark-relay",
        "write_paths": "",
    },
    {
        "role": "planka",
        "namespace": "planka",
        "service_accounts": "planka-vault",
        "read_paths": "planka/* shared/postmark-relay",
        "write_paths": "",
    },
    {
        "role": "bstein-dev-home",
        "namespace": "bstein-dev-home",
        "service_accounts": "bstein-dev-home,bstein-dev-home-vault-sync",
        "read_paths": "portal/* shared/chat-ai-keys-runtime shared/portal-e2e-client shared/postmark-relay "
        "mailu/mailu-initial-account-secret shared/harbor-pull",
        "write_paths": "",
    },
    {
        "role": "gitea",
        "namespace": "gitea",
        "service_accounts": "gitea-vault",
        "read_paths": "gitea/*",
        "write_paths": "",
    },
    {
        "role": "vaultwarden",
        "namespace": "vaultwarden",
        "service_accounts": "vaultwarden-vault",
        "read_paths": "vaultwarden/* mailu/mailu-initial-account-secret",
        "write_paths": "",
    },
    {
        "role": "sso",
        "namespace": "sso",
        "service_accounts": "sso-vault,sso-vault-sync,mas-secrets-ensure",
        "read_paths": "sso/* portal/bstein-dev-home-keycloak-admin shared/keycloak-admin "
        "shared/portal-e2e-client shared/postmark-relay shared/harbor-pull",
        "write_paths": "",
    },
    {
        "role": "mailu-mailserver",
        "namespace": "mailu-mailserver",
        "service_accounts": "mailu-vault-sync",
        "read_paths": "mailu/* shared/postmark-relay shared/harbor-pull",
        "write_paths": "",
    },
    {
        "role": "harbor",
        "namespace": "harbor",
        "service_accounts": "harbor-vault-sync",
        "read_paths": "harbor/* shared/harbor-pull",
        "write_paths": "",
    },
    {
        "role": "nextcloud",
        "namespace": "nextcloud",
        "service_accounts": "nextcloud-vault",
        "read_paths": "nextcloud/* shared/keycloak-admin shared/postmark-relay",
        "write_paths": "",
    },
    {
        "role": "comms",
        "namespace": "comms",
        "service_accounts": "comms-vault,atlasbot",
        "read_paths": "comms/* shared/chat-ai-keys-runtime shared/harbor-pull",
        "write_paths": "",
    },
    {
        "role": "jenkins",
        "namespace": "jenkins",
        "service_accounts": "jenkins",
        "read_paths": "jenkins/*",
        "write_paths": "",
    },
    {
        "role": "monitoring",
        "namespace": "monitoring",
        "service_accounts": "monitoring-vault-sync",
        "read_paths": "monitoring/* shared/postmark-relay shared/harbor-pull",
        "write_paths": "",
    },
    {
        "role": "logging",
        "namespace": "logging",
        "service_accounts": "logging-vault-sync",
        "read_paths": "logging/* shared/harbor-pull",
        "write_paths": "",
    },
    {
        "role": "pegasus",
        "namespace": "jellyfin",
        "service_accounts": "pegasus-vault-sync",
        "read_paths": "pegasus/* shared/harbor-pull",
        "write_paths": "",
    },
    {
        "role": "crypto",
        "namespace": "crypto",
        "service_accounts": "crypto-vault-sync",
        "read_paths": "crypto/* shared/harbor-pull",
        "write_paths": "",
    },
    {
        "role": "health",
        "namespace": "health",
        "service_accounts": "health-vault-sync",
        "read_paths": "health/*",
        "write_paths": "",
    },
    {
        "role": "game-stream",
        "namespace": "game-stream",
        "service_accounts": "game-stream-vault",
        "read_paths": "game-stream/*",
        "write_paths": "",
    },
    {
        "role": "maintenance",
        "namespace": "maintenance",
        "service_accounts": "ariadne,maintenance-vault-sync",
        "read_paths": "maintenance/ariadne-db portal/bstein-dev-home-keycloak-admin mailu/mailu-db-secret "
        "mailu/mailu-initial-account-secret comms/synapse-admin shared/harbor-pull",
        "write_paths": "",
    },
    {
        "role": "finance",
        "namespace": "finance",
        "service_accounts": "finance-vault",
        "read_paths": "finance/* shared/postmark-relay",
        "write_paths": "",
    },
    {
        "role": "finance-secrets",
        "namespace": "finance",
        "service_accounts": "finance-secrets-ensure",
        "read_paths": "",
        "write_paths": "finance/*",
    },
    {
        "role": "longhorn",
        "namespace": "longhorn-system",
        "service_accounts": "longhorn-vault,longhorn-vault-sync",
        "read_paths": "longhorn/* shared/harbor-pull",
        "write_paths": "",
    },
    {
        "role": "postgres",
        "namespace": "postgres",
        "service_accounts": "postgres-vault",
        "read_paths": "postgres/postgres-db",
        "write_paths": "",
    },
    {
        "role": "vault",
        "namespace": "vault",
        "service_accounts": "vault",
        "read_paths": "vault/*",
        "write_paths": "",
    },
    {
        "role": "sso-secrets",
        "namespace": "sso",
        "service_accounts": "mas-secrets-ensure",
        "read_paths": "shared/keycloak-admin",
        "write_paths": "harbor/harbor-oidc vault/vault-oidc-config comms/synapse-oidc "
        "logging/oauth2-proxy-logs-oidc finance/actual-oidc",
    },
    {
        "role": "crypto-secrets",
        "namespace": "crypto",
        "service_accounts": "crypto-secrets-ensure",
        "read_paths": "",
        "write_paths": "crypto/wallet-monero-temp-rpc-auth",
    },
    {
        "role": "comms-secrets",
        "namespace": "comms",
        "service_accounts": "comms-secrets-ensure,mas-db-ensure,mas-admin-client-secret-writer,othrys-synapse-signingkey-job",
        "read_paths": "",
        "write_paths": "comms/turn-shared-secret comms/livekit-api comms/synapse-redis comms/synapse-macaroon "
        "comms/atlasbot-credentials-runtime comms/synapse-db comms/synapse-admin comms/synapse-registration "
        "comms/mas-db comms/mas-admin-client-runtime comms/mas-secrets-runtime comms/othrys-synapse-signingkey",
    },
]


VAULT_ADMIN_POLICY = """
path "sys/auth" {
  capabilities = ["read"]
}
path "sys/auth/*" {
  capabilities = ["create", "update", "delete", "sudo", "read"]
}
path "auth/kubernetes/*" {
  capabilities = ["create", "update", "read"]
}
path "auth/oidc/*" {
  capabilities = ["create", "update", "read"]
}
path "sys/policies/acl" {
  capabilities = ["list"]
}
path "sys/policies/acl/*" {
  capabilities = ["create", "update", "read"]
}
path "sys/internal/ui/mounts" {
  capabilities = ["read"]
}
path "sys/mounts" {
  capabilities = ["read"]
}
path "sys/mounts/auth/*" {
  capabilities = ["read", "update", "sudo"]
}
path "kv/data/atlas/vault/*" {
  capabilities = ["read"]
}
path "kv/metadata/atlas/vault/*" {
  capabilities = ["list"]
}
path "kv/data/*" {
  capabilities = ["create", "update", "read", "delete", "patch"]
}
path "kv/metadata" {
  capabilities = ["list"]
}
path "kv/metadata/*" {
  capabilities = ["read", "list", "delete"]
}
path "kv/data/atlas/shared/*" {
  capabilities = ["create", "update", "read", "patch"]
}
path "kv/metadata/atlas/shared/*" {
  capabilities = ["list"]
}
""".strip()


DEV_KV_POLICY = """
path "kv/metadata" {
  capabilities = ["list"]
}
path "kv/metadata/atlas" {
  capabilities = ["list"]
}
path "kv/metadata/atlas/shared" {
  capabilities = ["list"]
}
path "kv/metadata/atlas/shared/*" {
  capabilities = ["list"]
}
path "kv/data/atlas/shared/*" {
  capabilities = ["read"]
}
""".strip()
