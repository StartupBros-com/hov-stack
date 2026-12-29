package main

import (
	"fmt"
	"regexp"
	"slices"
	"strings"

	"mvdan.cc/sh/v3/syntax"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/filepath"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/os"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/keep"
)

// The commands that delete what a provider keeps for you: servers, databases, buckets,
// projects. Read from each tool's own documentation in December 2026.
//
// A server, a disk or a resource group may be one the agent rented for a job and has to
// delete after it, or it goes on costing money. So one goes ahead when the command names
// it twice, and in a script that was written to clean up.
//
// Left out on purpose, because something is left to go back to: a delete that only works
// on what is empty (`aws s3 rb`, `gcloud storage buckets delete`), one the provider keeps
// a copy of unless told not to (`aws secretsmanager delete-secret`, `az keyvault delete`),
// and what a deploy puts back from the code (functions, services, single deployments).

// removal is one such command of a tool.
type removal struct {
	words  string                    // the words of the command, a|b where a word has more than one spelling
	does   string                    // what it does, to follow the command in a sentence
	with   string                    // it does so only with one of these options
	unless string                    // and not with one of these
	named  bool                      // it goes ahead when HOV_GUARD_REMOVE names everything it deletes
	rented bool                      // so does this, and a script may delete one: agents rent these for a job
	target string                    // the options that hold the name, where they usually say something else
	counts func(operand string) bool // it is about these operands only, nil when about any
	when   func(l line) bool         // it does so only when the options say this
}

// provider is one command line tool.
type provider struct {
	names    string // the names it is started by
	valued   string // its options whose value is the next word
	front    string // words that may stand in front of the command: `gcloud beta sql`
	rehearse string // options that make it only say what it would do, besides the usual ones
	packaged bool   // it comes as a package, so npx and the others start it too
	cluster  bool   // it acts on a Kubernetes cluster, which may be one on this machine
	sql      string // the command that hands SQL to a database, "" when none does
	sqlWith  string // and the option without which that database is a local one
	spared   string // things it deletes only when they are empty, or that stay for some days
	removals []removal
}

const (
	aServer   = "deletes a server and the disk in it"
	aDisk     = "deletes a disk and the data on it"
	aSnapshot = "deletes a backup"
	aDatabase = "deletes a hosted database with everything in it"
	aCluster  = "deletes a whole cluster and what runs on it"
	aProject  = "deletes a whole project and everything in it"
	aKey      = "ends a key: nothing encrypted with it can be read again"
	aFolder   = "deletes every file below a folder of a hosted bucket"
	aBucket   = "deletes a hosted bucket with every file in it"
	unlocks   = "switches off the protection that stops a delete"

	overGitLab    = "erases the GitLab server's database and puts an older one in its place"
	unlocksServer = unlocks + " or a rebuild"
	everything    = "deletes every resource this configuration manages: servers, databases, their disks and the data on them"
)

var providerTable = []provider{
	{
		names:    "aws",
		sql:      "athena|redshift-data|rds-data start-query-execution|execute-statement|batch-execute-statement",
		spared:   "bucket secret ecr/repository route53/zone sns/topic sns/application",
		valued:   "--endpoint-url --output --query --profile --region --color --ca-bundle --cli-read-timeout --cli-connect-timeout --cli-binary-format --cli-error-format --exclude --include --page-size --request-payer --attribute --value --disable-api-termination --disable-api-termination?",
		rehearse: "--dryrun --generate-cli-skeleton",
		removals: []removal{
			{words: "s3 rb", does: aBucket, with: "--force"},
			{words: "s3 rm", does: aFolder, with: "--recursive", named: true},
			{words: "s3api delete-objects", does: "deletes a list of files from a hosted bucket"},
			{words: "ec2 terminate-instances", does: aServer, rented: true},
			{words: "ec2 modify-instance-attribute", does: unlocks, with: "--no-disable-api-termination"},
			{words: "ec2 modify-instance-attribute", does: unlocks, when: unlocksInstance},
			{words: "ec2 delete-volume", does: aDisk, rented: true},
			{words: "ec2 delete-snapshot", does: aSnapshot},
			{words: "rds delete-db-instance|delete-db-cluster", does: aDatabase},
			{words: "docdb|neptune delete-db-cluster|delete-db-instance", does: aDatabase},
			{words: "rds|docdb|neptune modify-db-instance|modify-db-cluster|modify-global-cluster", does: unlocks, with: "--no-deletion-protection"},
			{words: "rds delete-db-snapshot|delete-db-cluster-snapshot|delete-db-instance-automated-backup", does: aSnapshot},
			{words: "dynamodb delete-table", does: aDatabase},
			{words: "sesv2 delete-contact-list", does: "deletes a mailing list and every contact on it", named: true, target: "--contact-list-name"},
			{words: "dynamodb update-table", does: unlocks, with: "--no-deletion-protection-enabled"},
			{words: "dynamodb delete-backup", does: aSnapshot},
			{words: "elasticache delete-replication-group|delete-cache-cluster|delete-serverless-cache", does: aDatabase},
			{words: "redshift delete-cluster", does: aDatabase},
			{words: "opensearch delete-domain", does: aDatabase},
			{words: "es delete-elasticsearch-domain", does: aDatabase},
			{words: "efs|fsx delete-file-system", does: "deletes a file system and every file in it"},
			{words: "backup delete-recovery-point", does: aSnapshot},
			{words: "cloudformation delete-stack", does: everything},
			{words: "eks delete-cluster", does: aCluster},
			{words: "elasticbeanstalk terminate-environment", does: "deletes an environment with its servers and any database made with it"},
			{words: "secretsmanager delete-secret", does: "deletes a secret with no time to take it back", with: "--force-delete-without-recovery"},
			{words: "ecr delete-repository", does: "deletes a repository with every image in it", with: "--force"},
			{words: "cognito-idp delete-user-pool", does: "deletes every user account in the pool"},
			{words: "lightsail delete-instance", does: aServer, rented: true},
			{words: "lightsail delete-relational-database", does: aDatabase},
			{words: "lightsail delete-disk", does: aDisk, rented: true},
			{words: "kinesis delete-stream", does: "deletes a stream with the records in it"},
			{words: "organizations close-account", does: "closes a whole AWS account"},
			{words: "kms schedule-key-deletion", does: aKey},
			{words: "logs delete-log-group", does: "deletes a log with every record in it", named: true},
			{words: "s3api delete-object", does: "deletes a stored version of a file, the copy that versions are kept for", with: "--version-id", named: true},
		},
	},
	{
		names:  "gcloud",
		spared: "bucket service dns/zone firestore/index",
		valued: "--account --billing-project --configuration --flags-file --flatten --format --project --verbosity --access-token-file --impersonate-service-account --trace-token --zone --region --location --instance -z -i --delete-disks --keep-disks",
		front:  "alpha beta preview",
		removals: []removal{
			{words: "secrets versions destroy", does: "destroys a version of a secret for good", named: true},
			{words: "projects delete", does: aProject, named: true}, // it can be restored for 30 days
			{words: "compute instances delete", does: aServer, rented: true},
			{words: "compute instances update", does: unlocks, with: "--no-deletion-protection"},
			{words: "compute disks delete", does: aDisk, rented: true},
			{words: "compute snapshots delete", does: aSnapshot},
			{words: "sql instances|databases delete", does: aDatabase},
			{words: "sql instances patch", does: unlocks, with: "--no-deletion-protection"},
			{words: "sql backups delete", does: aSnapshot},
			{words: "spanner instances|databases delete", does: aDatabase},
			{words: "bigtable instances delete", does: aDatabase},
			{words: "firestore databases delete", does: aDatabase},
			{words: "firestore databases update", does: unlocks, with: "--no-delete-protection"},
			{words: "firestore bulk-delete", does: "deletes every document of a hosted database or of the collections named"},
			{words: "alloydb clusters|instances delete", does: aDatabase},
			{words: "redis instances delete", does: aDatabase},
			{words: "filestore instances delete", does: "deletes a file system and every file in it"},
			{words: "container clusters delete", does: aCluster},
			{words: "secrets delete", does: "deletes a secret and every version of it"},
			{words: "kms keys versions destroy", does: aKey},
			{words: "logging buckets|logs delete", does: "deletes a log with every record in it", named: true},
			{words: "storage rm", does: aFolder, with: "-r -R --recursive", named: true},
			{words: "storage rm", does: aFolder, counts: everyObject, named: true},
		},
	},
	{
		names:  "gsutil",
		valued: "-h -o -u -i --impersonate-service-account --trace-token --perf-trace-token",
		removals: []removal{
			{words: "rm|del|delete|remove", does: aFolder, with: "-r -R", named: true},
			{words: "rm|del|delete|remove", does: aFolder, counts: everyObject, named: true},
		},
	},
	{
		names:  "bq",
		valued: "--project_id --dataset_id --location --format --job_id --api --bigqueryrc --max_rows -n",
		sql:    "query",
		removals: []removal{
			{words: "rm", does: "deletes a dataset with every table in it", with: "-r --recursive", named: true},
		},
	},
	{
		names:  "az",
		spared: "keyvault secret account app",
		valued: "--output -o --query --subscription --resource-group -g --mode -m --force-deletion --force-deletion? --force-deletion-types -f",
		// `az deployment ... --what-if` only shows the changes.
		rehearse: "--what-if -w",
		removals: []removal{
			{words: "group delete", does: "deletes a whole resource group and everything in it", rented: true, target: "-g --resource-group"},
			{words: "vm delete", does: aServer, rented: true},
			{words: "disk delete", does: aDisk, rented: true},
			{words: "snapshot delete", does: aSnapshot},
			{words: "storage account delete", does: "deletes a storage account with every file in it"},
			{words: "storage container delete", does: aBucket},
			{words: "storage blob delete-batch", does: "deletes every matching file of a hosted bucket"},
			{words: "pipelines delete", does: "deletes a pipeline with the record of its runs", named: true, target: "--id"},
			{words: "pipelines variable-group delete", does: "deletes a whole set of secrets", named: true, target: "--group-id --id"},
			{words: "sql server|db delete", does: aDatabase},
			{words: "postgres|mysql flexible-server delete", does: aDatabase},
			{words: "mysql|mariadb server delete", does: aDatabase},
			{words: "postgres|mysql flexible-server db delete", does: aDatabase},
			{words: "cosmosdb delete", does: aDatabase},
			{words: "cosmosdb sql database|container delete", does: aDatabase},
			{words: "cosmosdb mongodb database|collection delete", does: aDatabase},
			{words: "redis delete", does: aDatabase},
			{words: "aks delete", does: aCluster},
			{words: "acr delete", does: "deletes a registry with every image in it"},
			{words: "keyvault purge", does: "deletes a key vault for good, past the time it could be taken back"},
			{words: "keyvault secret|key|certificate purge", does: "deletes a key or a secret for good, past the time it could be taken back"},
			{words: "resource delete", does: "deletes any kind of resource, with what it holds"},
			{words: "deployment group create", does: "deletes everything in the resource group that the template does not name", with: "--mode=Complete -m=Complete"},
			{words: "stack group|sub|mg delete", does: everything, with: "--action-on-unmanage=deleteAll --action-on-unmanage=deleteResources --delete-all --delete-resources"},
		},
	},
	{
		names:    "helm",
		valued:   "--kube-context --kubeconfig -n --namespace --kube-apiserver --kube-token --kube-as-user --kube-as-group --kube-ca-file --kube-tls-server-name --registry-config --repository-cache --repository-config --burst-limit --qps --timeout --description --cascade",
		cluster:  true,
		removals: []removal{{words: "uninstall|del|delete|un", does: "deletes a release with everything it installed, volumes included", named: true}},
	},
	{
		names:    "pulumi",
		valued:   "-C --cwd --color -v --verbose --tracing --profiling -s --stack --config-file -m --message -p --parallel -t --target",
		rehearse: "--preview-only",
		removals: []removal{
			{words: "destroy|down|dn", does: everything},
			{words: "stack rm|remove|delete", does: "forgets a stack that still has resources, which are then left running with nothing managing them", with: "-f --force"},
		},
	},
	{
		names:    "cdk",
		valued:   "-a --app --build -c --context -p --plugin --profile --region --proxy --ca-bundle-path -r --role-arn -o --output --unstable",
		packaged: true,
		removals: []removal{{words: "destroy", does: everything}},
	},
	{
		names:    "cdktf",
		valued:   "-a --app -o --output",
		packaged: true,
		removals: []removal{{words: "destroy", does: everything}},
	},
	{
		names:    "serverless sls",
		valued:   "-c --config -s --stage -r --region --aws-profile --app --org",
		packaged: true,
		removals: []removal{{words: "remove", does: everything}},
	},
	{
		names:    "eksctl",
		valued:   "-v --verbose -C --color -f --config-file -n --name -r --region -p --profile",
		removals: []removal{{words: "delete cluster", does: aCluster}},
	},
	{
		names:  "doctl",
		valued: "--config -c --api-url -u --access-token -t --output -o --context --http-retry-max --http-retry-wait-max --http-retry-wait-min",
		removals: []removal{
			{words: "compute droplet|d delete|d|del|rm", does: aServer, rented: true},
			{words: "compute volume delete|d|rm", does: aDisk, rented: true},
			{words: "compute snapshot|s delete|d|rm", does: aSnapshot},
			{words: "databases|database|db|dbs|d delete|rm", does: aDatabase},
			{words: "databases|database|db|dbs|d db delete|rm", does: aDatabase},
			{words: "kubernetes|kube|k8s|k cluster|clusters|c delete|d|rm", does: aCluster},
			{words: "apps|app|a delete|d|rm", does: "deletes a whole app with its settings and any database made with it"},
		},
	},
	{
		names:    "vercel vc",
		spared:   "env",
		valued:   "--cwd --local-config -A --global-config -Q --scope -S --token -t --team -T --api",
		packaged: true,
		removals: []removal{
			{words: "remove|rm", does: "deletes a whole project with its deployments, domains and settings", counts: wholeProject},
			{words: "project|projects delete|rm|remove|del", does: "deletes a whole project with its deployments, domains and settings"},
			{words: "blob empty-store|delete-store", does: aBucket},
			{words: "blob store remove|rm|delete|del", does: aBucket},
		},
	},
	{
		names:  "fly flyctl",
		spared: all, // a machine, which holds nothing of its own
		valued: "--access-token -t -a --app -c --config",
		removals: []removal{
			{words: "apps|app destroy|delete|remove|rm", does: "deletes a whole app with its machines and volumes"},
			{words: "destroy", does: "deletes a whole app with its machines and volumes"},
			{words: "volumes|volume|vol|v destroy|delete|rm", does: aDisk},
			{words: "mpg destroy|delete|remove|rm", does: aDatabase},
			{words: "redis destroy|delete|remove|rm", does: aDatabase},
			{words: "storage destroy|delete|remove|rm", does: "deletes a bucket with everything in it", named: true},
		},
	},
	{
		names:  "heroku",
		valued: "-a --app -r --remote --confirm -c",
		sql:    "pg:psql",
		removals: []removal{
			{words: "apps:destroy|destroy|apps:delete", does: "deletes a whole app with its add-ons, databases included"},
			{words: "pg:reset", does: "empties a hosted database"},
			{words: "addons:destroy|addons:remove", does: "deletes an add-on with its data, which for a database is all of it"},
		},
	},
	{
		names:    "wrangler",
		spared:   "bucket",
		valued:   "--config -c --cwd --env -e --env-file --profile --command --file",
		packaged: true,
		sql:      "d1 execute",
		sqlWith:  "--remote",
		removals: []removal{
			{words: "delete", does: "deletes a Worker with its secrets"},
			{words: "d1 delete", does: aDatabase},
			{words: "kv namespace delete", does: "deletes a store with every key in it"},
			{words: "kv bulk delete", does: "deletes a list of keys from a hosted store", with: "--remote"},
		},
	},
	{
		names:    "netlify ntl",
		valued:   "--filter --auth -s --site",
		packaged: true,
		removals: []removal{{words: "sites:delete", does: "deletes a whole site with its settings"}},
	},
	{
		names:    "firebase firebase-tools",
		valued:   "--project -P --account --token --config -c --database --instance",
		packaged: true,
		removals: []removal{
			{words: "firestore:delete", does: "deletes whole collections of a hosted database", with: "-r --recursive --all-collections"},
			{words: "firestore:databases:delete", does: aDatabase},
			{words: "database:remove", does: "deletes everything below a path of a hosted database", named: true},
		},
	},
	{
		names:    "railway",
		valued:   "-p --project -e --environment -s --service -v --volume",
		packaged: true,
		removals: []removal{
			{words: "delete|rm|remove", does: aProject},
			{words: "project|projects delete|rm|remove", does: aProject},
			{words: "environment|env delete|rm|remove", does: "deletes a whole environment with its databases"},
			{words: "volume delete|rm|remove", does: aDisk, named: true, target: "-v --volume"}, // it can be restored for 48 hours
		},
	},
	{
		names:    "neon neonctl",
		valued:   "--api-key --config-dir --context-file --output -o --profile --api-host --oauth-host --client-id --project-id --branch --org-id",
		packaged: true,
		removals: []removal{
			{words: "projects|project delete", does: aProject, named: true}, // it can be restored for 7 days
			{words: "branches|branch delete", does: "deletes a branch with its database", named: true},
			{words: "branches|branch reset", does: "replaces a branch with its parent, so what only the branch held is gone", unless: "--preserve-under-name", named: true},
			{words: "databases|database|db delete", does: aDatabase},
			{words: "snapshots|snapshot delete", does: aSnapshot},
			{words: "buckets|bucket delete", does: aBucket},
		},
	},
	{
		names:  "turso",
		valued: "--config-path -c",
		sql:    "db shell",
		removals: []removal{
			{words: "db|group destroy", does: aDatabase},
		},
	},
	{
		names:  "pscale",
		valued: "--api-token --api-url --config --format -f --service-token --service-token-id --service-token-name --org",
		removals: []removal{
			{words: "database|db delete|rm", does: aDatabase},
			{words: "keyspace delete|rm", does: aDatabase},
			{words: "branch delete|rm", does: "deletes a branch of a hosted database", named: true},
			{words: "backup delete|rm", does: aSnapshot},
		},
	},
	{
		names:  "atlas",
		valued: "--profile -P --projectId --clusterName --type",
		removals: []removal{
			{words: "clusters|cluster delete|rm", does: aDatabase + ", and its backups"},
			{words: "backups|backup snapshots|snapshot delete|rm", does: aSnapshot},
			{words: "projects|project delete|rm", does: aProject},
			{words: "deployments|deployment delete|rm", does: aDatabase, unless: "--type=LOCAL"},
		},
	},
	{
		names: "influx",
		sql:   "-",
		removals: []removal{
			{words: "bucket|org|organization delete", does: aDatabase},
		},
	},
	{names: "clickhouse-client clickhouse", valued: "-q --query -h --host --port -u --user --password -d --database", sql: "-"},
	{names: "cqlsh", valued: "-e --execute -u --username -p --password -k --keyspace -f --file", sql: "-"},
	{names: "snowsql", valued: "-q --query -a --accountname -u --username -d --dbname -s --schemaname -c --connection -f --filename", sql: "-"},
	{names: "cockroach", valued: "-e --execute --url --host -u --user -d --database --certs-dir", sql: "sql"},
	{
		names:    "mysqladmin mariadb-admin",
		valued:   "-u --user -h --host -P --port -S --socket --default-character-set --defaults-file --defaults-extra-file --protocol",
		removals: []removal{{words: "drop", does: "deletes a whole database, and nothing on this machine keeps a copy of it", named: true}},
	},
	{
		names:    "jenkins-cli",
		valued:   "-s -auth -i -user",
		removals: []removal{{words: "delete-job", does: "deletes a job with the record of its builds", named: true}},
	},
	{
		names:    "apigeecli",
		valued:   "--org -o --name -n --token -t --account -a --region -r",
		removals: []removal{{words: "envs|environments delete", does: "deletes a whole environment", named: true, target: "--name -n"}},
	},
	{
		names:    "atmos",
		valued:   "-s --stack --base-path --config --config-path --logs-level --logs-file",
		removals: []removal{{words: "terraform|tofu clean", does: "deletes the state kept in local files, without which Terraform no longer knows what it made", with: "--everything --force -f"}},
	},
	{names: "gitlab-backup", removals: []removal{{words: "restore", does: overGitLab}}},
	{names: "gitlab-rake", removals: []removal{{words: "gitlab:backup:restore", does: overGitLab}}},
	{names: "doppler", removals: []removal{{words: "configs|environments delete", does: "deletes a whole set of secrets", named: true}}},
	{names: "circleci", removals: []removal{{words: "context delete", does: "deletes a whole set of secrets", named: true}}},
	{
		names:  "terragrunt",
		valued: "--working-dir --log-level --log-format --log-custom-format --experiment --strict-control --terragrunt-working-dir --terragrunt-config --config",
		removals: []removal{
			{words: "destroy", does: everything},
			{words: "run|run-all destroy", does: everything},
			{words: "stack run destroy", does: everything},
			{words: "apply", does: everything, with: "-destroy --destroy"},
			{words: "run|run-all apply", does: everything, with: "-destroy --destroy"},
		},
	},
	{
		names:    "sam",
		valued:   "--stack-name --region --profile --config-file --config-env --s3-bucket --s3-prefix",
		removals: []removal{{words: "delete", does: everything}},
	},
	{
		names:    "eb",
		valued:   "--profile --region -r",
		removals: []removal{{words: "terminate", does: "deletes an environment with its servers and any database made with it"}},
	},
	{
		names:    "amplify",
		packaged: true,
		removals: []removal{
			{words: "delete", does: aProject},
			{words: "env remove", does: "deletes a whole environment with its databases"},
		},
	},
	{
		names:    "copilot",
		valued:   "-a --app -e --env -n --name",
		removals: []removal{{words: "app|env delete", does: "deletes an app or an environment with what runs in it"}},
	},
	{
		names:    "sst",
		valued:   "--stage --config --target",
		packaged: true,
		removals: []removal{{words: "remove", does: everything}},
	},
	{
		names:    "rclone",
		valued:   "--config --log-file --log-level --transfers --checkers --retries --bwlimit --cache-dir --password-command --backup-dir -f --filter --filter-from --include --exclude --exclude-from --min-age --max-age",
		rehearse: "-n",
		removals: []removal{{words: "purge|delete", does: aFolder, named: true, counts: remotePath}},
	},
	{
		names:    "s3cmd",
		valued:   "-c --config --host --host-bucket --region --ca-certs --ssl-cert --ssl-key --limit-rate --max-retries --exclude --include --exclude-from --add-header",
		rehearse: "-n",
		removals: []removal{
			{words: "rb", does: aBucket, with: "-r --recursive -f --force"},
			{words: "del|rm", does: aFolder, with: "-r --recursive", named: true},
		},
	},
	{
		names:    "s5cmd",
		valued:   "--numworkers -r --retry-count --endpoint-url --log --request-payer --profile --credentials-file --exclude --include",
		removals: []removal{{words: "rm", does: "deletes every matching file of a hosted bucket", named: true, counts: pattern}},
	},
	{
		names:    "mc mcli",
		valued:   "-C --config-dir --resolve --limit-upload --limit-download -H --custom-header --older-than --newer-than",
		rehearse: "--fake",
		removals: []removal{
			{words: "rb", does: aBucket, with: "--force", named: true},
			{words: "rm", does: aFolder, with: "-r --recursive", named: true},
		},
	},
	{
		names:    "azcopy",
		valued:   "--cap-mbps --output-type --output-level --log-level --include-pattern --exclude-pattern --include-path --exclude-path",
		removals: []removal{{words: "remove|rm|r", does: aFolder, with: "--recursive", named: true}},
	},
	{
		names:    "borg",
		valued:   "--lock-wait --umask --rsh --remote-path --debug-topic --upload-ratelimit --remote-ratelimit -r --repo",
		rehearse: "-n --cache-only",
		removals: []removal{{words: "delete|repo-delete|rdelete", does: aSnapshot, named: true}},
	},
	{
		names:   "velero",
		valued:  "--kubeconfig -n --namespace --kubecontext --features -l --selector",
		cluster: true,
		removals: []removal{
			{words: "backup delete", does: aSnapshot},
			{words: "delete backup|backups", does: aSnapshot},
		},
	},
	{
		names:    "argocd",
		valued:   "--server --auth-token --config --argocd-context --kube-context -H --header --grpc-web-root-path -l --selector -p --propagation-policy",
		removals: []removal{{words: "app|appset delete", does: "deletes an application with every resource it runs", unless: "--cascade=false", named: true}},
	},
	{
		names:    "etcdctl",
		valued:   "--endpoints --cacert --cert --key --user --password -w --write-out --dial-timeout --command-timeout -d --discovery-srv",
		removals: []removal{{words: "del", does: "deletes every key from there on out of the store a cluster keeps its state in", with: "--prefix --from-key", named: true}},
	},
	{
		names:  "vault bao",
		valued: "-address -namespace --address --namespace",
		removals: []removal{
			{words: "secrets disable", does: "deletes a whole store of secrets", named: true},
			{words: "kv destroy", does: "deletes versions of a secret for good", named: true},
			{words: "kv metadata delete", does: "deletes a secret with every version of it", named: true},
		},
	},
	{
		names:  "kamal",
		valued: "-d --destination -c --config-file -h --hosts -r --roles --version",
		removals: []removal{
			{words: "accessory remove", does: "removes a service the app relies on, such as its database, with the data folder", named: true},
			{words: "remove", does: "removes the app from its servers with its database and the other services beside it"},
		},
	},
	{
		names:  "databricks",
		valued: "--profile -p --target -t --output -o",
		spared: "cluster", // which it stops, and keeps the settings of
		removals: []removal{
			{words: "fs rm", does: aFolder, with: "-r --recursive", named: true},
			{words: "secrets delete-scope", does: "deletes a whole store of secrets", named: true},
		},
	},
	{
		names:    "restic",
		valued:   "-r --repo --repository-file -p --password-file --password-command -o --option --cacert --cache-dir --key-hint --tag --host -H --path",
		rehearse: "-n --dry-run",
		removals: []removal{{words: "forget", does: "deletes every backup there is", with: "--unsafe-allow-remove-all"}},
	},
	{
		names:    "rabbitmqctl",
		valued:   "-n --node -p --vhost -t --timeout",
		removals: []removal{{words: "reset|force_reset", does: "deletes every queue, message, user and setting of a message server"}},
	},
	{
		names:  "runpodctl",
		valued: "--apiKey",
		removals: []removal{
			{words: "network-volume|volume delete|remove", does: aDisk},
		},
	},
}

// kubectl's options, which stand on either side of its command.
const kubectlValued = "--as --as-group --as-uid --cache-dir --certificate-authority --client-certificate --client-key --cluster --context --kubeconfig -n --namespace --password --profile --request-timeout -s --server --tls-server-name --token --user --username -v --v -l --selector --timeout --grace-period --field-selector -f --filename -k --kustomize -o --output -c --container"

// A single deployment is put back by the next deploy: it is named by its address or its id.
func wholeProject(operand string) bool {
	return !strings.Contains(operand, ".") && !strings.HasPrefix(operand, "dpl_")
}

// rclone names a remote as remote:path, and works on the folders of this machine too.
func remotePath(operand string) bool { return strings.Contains(operand, ":") }

func pattern(operand string) bool { return strings.ContainsAny(operand, "*?") }

// providers finds a tool by the name it was started under.
var providers = func() map[string]*provider {
	all := map[string]*provider{}
	for i := range providerTable {
		for _, name := range strings.Fields(providerTable[i].names) {
			all[name] = &providerTable[i]
		}
	}
	return all
}()

// option is one option of a command, with the value it was given or "".
type option struct{ name, value string }

// line is a command as its own tool reads it.
type line struct {
	words   []string
	behind  []bool   // the word follows an option that is not listed, and may be its value
	of      []string // that option
	options []option
}

// readLine tells options and their values from the words of a command. An option that is
// not listed is taken for a switch: its value is then one word more.
// An option in valued that is also there with a ? behind it can stand without a value.
func readLine(args, valued []string) line {
	var l line
	for behind := false; len(args) > 0; {
		arg := args[0]
		if arg == "--" {
			l.words = append(l.words, args[1:]...)
			l.behind = append(l.behind, make([]bool, len(args)-1)...)
			l.of = append(l.of, make([]string, len(args)-1)...)
			break
		}
		if len(arg) < 2 || arg[0] != '-' {
			option := ""
			if behind {
				option = l.options[len(l.options)-1].name
			}
			l.words, l.behind, l.of, args = append(l.words, arg), append(l.behind, behind), append(l.of, option), args[1:]
			behind = false
			continue
		}
		name, value, given := strings.Cut(arg, "=")
		alone := len(args) < 2 || strings.HasPrefix(args[1], "-")
		if held, rest, ok := valueOption(args, valued...); ok && !(alone && !given && slices.Contains(valued, name+"?")) {
			if !given && len(rest) == len(args)-1 {
				name = arg[:2] // -nprod
			}
			l.options, args, behind = append(l.options, option{name, held}), rest, false
			continue
		}
		l.options, args, behind = append(l.options, option{name, value}), args[1:], !given
	}
	return l
}

// has reports one of these options, switched on. Written as --mode=Complete it has to
// have that value. A letter may stand among others: -rf holds -r.
func (l line) has(list string) bool {
	return slices.ContainsFunc(strings.Fields(list), func(want string) bool {
		name, value, exact := strings.Cut(want, "=")
		return slices.ContainsFunc(l.options, func(o option) bool {
			switch {
			case o.name == name && exact:
				return strings.EqualFold(o.value, value)
			case o.name == name:
				return !strings.EqualFold(o.value, "false")
			}
			return !exact && len(name) == 2 && name[1] != '-' && o.value == "" &&
				!strings.HasPrefix(o.name, "--") && strings.Trim(o.name[1:], letters) == "" && strings.Contains(o.name, name[1:])
		})
	})
}

const letters = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"

// value gives what the last of these options was set to.
func (l line) value(names ...string) (value string) {
	for _, o := range l.options {
		if slices.Contains(names, o.name) {
			value = o.value
		}
	}
	return value
}

// rehearsed reports that the command only says what it would do, or how it is used.
func (l line) rehearsed(p *provider) bool {
	if l.has("--no-dry-run") { // the last one counts, and nobody writes both to be told what would happen
		return l.has("--help")
	}
	return l.has("--help --dry-run=client --dry-run=server --dry-run=true --dry-run=") ||
		l.has("-h") && !slices.Contains(strings.Fields(p.valued), "-h") || p.rehearse != "" && l.has(p.rehearse)
}

// follows reports how many words of the line this command takes, 0 when it is another one.
func (l line) follows(command string) int {
	spellings := strings.Fields(command)
	if len(l.words) < len(spellings) {
		return 0
	}
	for i, spelling := range spellings {
		if !slices.Contains(strings.Split(spelling, "|"), l.words[i]) {
			return 0
		}
	}
	return len(spellings)
}

// unlocksInstance knows the two longer ways to say --no-disable-api-termination.
func unlocksInstance(l line) bool {
	return strings.Contains(strings.ToLower(l.value("--disable-api-termination")), "false") ||
		strings.EqualFold(l.value("--attribute"), "disableApiTermination") && strings.EqualFold(l.value("--value"), "false")
}

// provider refuses what a cloud, hosting or storage tool would delete for good.
func (d *decider) provider(run running, input shellInputData) {
	name, args := run.name, d.spelled(run)
	if runners[name] {
		name, args = startedIn(name, args)
		if p := providers[name]; p == nil || !p.packaged {
			return
		}
	}
	p := providers[name]
	l := readLine(args, strings.Fields(p.valued))
	for len(l.words) > 0 && slices.Contains(strings.Fields(p.front), l.words[0]) {
		l.words, l.behind, l.of = l.words[1:], l.behind[1:], l.of[1:]
	}
	if p.sql != "" && (p.sql == "-" || l.follows(p.sql) > 0) && (p.sqlWith == "" || l.has(p.sqlWith)) {
		d.carries(l, input)
	}
	if l.rehearsed(p) || !d.remotely() && (onThisMachine(l.value("--endpoint-url")) || local(name, run.set)) {
		return
	}
	if at := l.follows("s3 sync"); name == "aws" && at > 0 && l.has("--delete") && len(l.words) == at+2 {
		d.mirrored(run, "aws s3 sync --delete", l.words[at:at+1], l.words[at+1])
	} else if at := l.follows("sync"); name == "rclone" && at > 0 && len(l.words) == at+2 {
		d.mirrored(run, "rclone sync", l.words[at:at+1], l.words[at+1])
	} else if at := l.follows("mirror"); (name == "mc" || name == "mcli") && at > 0 && l.has("--remove") && len(l.words) == at+2 {
		d.mirrored(run, name+" mirror --remove", l.words[at:at+1], l.words[at+1])
	} else if at := l.follows("sync"); name == "azcopy" && at > 0 && l.has("--delete-destination") && len(l.words) >= at+2 {
		d.mirrored(run, "azcopy sync --delete-destination", l.words[at:at+1], l.words[at+1])
	}
	listed := false
	for _, r := range p.removals {
		n := l.follows(r.words)
		listed = listed || n > 0
		if n == 0 || r.with != "" && !l.has(r.with) || r.unless != "" && l.has(r.unless) || r.when != nil && !r.when(l) {
			continue
		}
		operands := l.words[n:]
		if len(operands) > 0 && (operands[0] == "help" || r.counts != nil && !slices.ContainsFunc(operands, r.counts)) {
			continue
		}
		if p.cluster && d.localCluster(run, l.value("--kube-context", "--kubecontext"), l.value("--kubeconfig"), l.value("--kube-apiserver")) {
			return
		}
		command := name + " " + strings.Join(l.words[:n], " ")
		if r.named || r.rented {
			if len(operands) == 0 { // --name=web, where --name web leaves a word
				for _, o := range l.options {
					if o.value != "" && !slices.Contains(strings.Fields(p.valued), o.name) {
						operands = append(operands, o.value)
					}
				}
			}
			if name := l.value(strings.Fields(r.target)...); name != "" && len(operands) == 0 {
				operands = []string{name}
			}
			if r.rented && d.scripted && len(operands) == 1 && !l.has("--tag-name") {
				return
			}
			d.byName(run, command, r.does, "what it deletes", operands)
			return
		}
		d.refuse(answer{Rule: ruleCloud, Fixed: true}, refused, fmt.Sprintf("`%s` %s.", command, r.does), askFirst)
		return
	}
	// A command of the table that got here is one of its exceptions.
	if !listed && !p.cluster {
		d.service(run, name, l, strings.Fields(p.spared))
	}
}

// builtFolder is a folder whose name says that a build makes it again, and storesFiles a
// bucket or folder whose name says that it holds what people or a backup put there.
var (
	builtFolder = regexp.MustCompile(`(?i)(?:^|[/:._-])(?:dist|build|out|coverage|cache|node_modules)(?:[._-][^/:]*)?/*$`)
	storesFiles = regexp.MustCompile(`(?i)(?:^|[/:._-])(?:backups?|uploads?)(?:[._-][^/:]*)?:?/*$`)
)

// mirrored refuses copying nothing over what is stored elsewhere, which empties it, and
// copying a build over backups or uploads. An empty folder that an earlier part of the
// command may still fill is not judged.
func (d *decider) mirrored(run running, command string, from []string, to string) {
	if len(from) == 1 && !strings.Contains(from[0], ":") && builtFolder.MatchString(from[0]) && !storesFiles.MatchString(from[0]) &&
		strings.Contains(to, ":") && storesFiles.MatchString(to) && !builtFolder.MatchString(to) {
		d.byName(run, command, "makes the destination the same as its source. The source is a folder that a build makes, so this would delete the backups or uploads that are not in it", "the destination", []string{to})
		return
	}
	if d.busy || run.cwd == "" || d.away {
		return
	}
	for _, folder := range from {
		if strings.ContainsAny(folder, dynamic+string(rune(elsewhere))) {
			return
		}
		if !filepath.IsAbs(folder) {
			folder = filepath.Join(run.cwd, folder)
		}
		if held, err := os.ReadDir(folder); err != nil || len(held) > 0 {
			return
		}
	}
	d.byName(run, command, "makes the destination the same as its source, and the source is an empty folder: everything there is deleted", "the destination", []string{to})
}

// byName refuses a removal unless HOV_GUARD_REMOVE names each thing it is about. That
// list is cut at every colon, so of s3://bucket/path it holds //bucket/path.
func (d *decider) byName(run running, command, does, what string, operands []string) {
	names := make([]string, len(operands))
	for i, operand := range operands {
		names[i] = operand[strings.LastIndex(operand, ":")+1:]
	}
	if len(names) > 0 && d.onlyAsked(run, names) {
		return
	}
	d.refuse(answer{Rule: ruleCloud}, refused, fmt.Sprintf("`%s` %s.", command, does),
		keep.Meant("write out the name of %s in front of the command: %s=<name> %s ...", what, keep.Named, command))
}

// everyObject reports a name that ends in nothing but wildcards: gs://bucket/** is every
// file in the bucket, with no -r written.
func everyObject(operand string) bool {
	last := operand[strings.LastIndex(operand, "/")+1:]
	return strings.Contains(operand, "://") && strings.Contains(last, "*") && strings.Trim(last, "*?.") == ""
}

// carries judges the SQL a tool hands to a database: an argument, an option's value, or
// what it reads.
func (d *decider) carries(l line, input shellInputData) {
	texts := append(slices.Clone(l.words), input.text())
	for _, o := range l.options {
		texts = append(texts, o.value)
	}
	for _, text := range texts {
		d.statement(sqlLoss(text, "psql", true))
	}
}

// The contexts that Docker Desktop, kind, k3d and the like make for a cluster on this
// machine. Such a cluster is made again in a minute.
var onLocalCluster = regexp.MustCompile(`^(?:kind|k3d|colima)-.|^(?:minikube|docker-desktop|rancher-desktop|colima|orbstack)$`)

// localCluster reports that a command goes to a cluster on this machine: the context it
// names is one, or it names none and the one in use is.
func (d *decider) localCluster(run running, context, config, server string) bool {
	if server != "" && !onThisMachine(server) { // it wins over the one the context names
		return false
	}
	if context != "" {
		return onLocalCluster.MatchString(context)
	}
	if server != "" || config != "" || d.away || run.other || d.movesCluster() {
		return false
	}
	files := filepath.SplitList(os.Getenv("KUBECONFIG"))
	if len(files) == 0 {
		files = []string{filepath.Join(d.homeVar, ".kube/config")}
	}
	for _, file := range files {
		text, err := os.ReadFile(file)
		if err != nil {
			continue
		}
		if used := contextInUse.FindSubmatch(text); used != nil {
			return onLocalCluster.Match(used[1])
		}
	}
	return false
}

func (d *decider) kubectlHere(run running, l line) bool {
	return d.localCluster(run, l.value("--context"), l.value("--kubeconfig"), l.value("--server", "-s"))
}

// movesCluster reports that something in the whole command may change the cluster in use.
func (d *decider) movesCluster() bool {
	if d.moves == nil {
		found := clusterMoves.MatchString(d.typed)
		d.moves = &found
	}
	return *d.moves
}

var (
	contextInUse = regexp.MustCompile(`(?m)^current-context:[ \t]*["']?([^\s"']+)`)
	// What changes the cluster in use before the command that deletes runs.
	clusterMoves = regexp.MustCompile(`KUBECONFIG|HOME=|use-context|set-context|kubectx|kubeconfig|get-credentials`)
)

// What goes with each kind of Kubernetes object, for the kinds that hold something. The
// others are put back by applying their manifests again.
var clusterKinds = map[string]string{
	"namespace": "a namespace with everything in it, volumes included",
	"project":   "a project with everything in it, volumes included",
	"volume":    "a volume claim, and with most storage the data on it",
	"type":      "a type of object, and with it every object of that type in the cluster",
}

var kindNames = map[string]string{
	"namespace": "namespace", "namespaces": "namespace", "ns": "namespace",
	"project": "project", "projects": "project",
	"persistentvolumeclaim": "volume", "persistentvolumeclaims": "volume", "pvc": "volume",
	"persistentvolume": "volume", "persistentvolumes": "volume", "pv": "volume",
	"customresourcedefinition": "type", "customresourcedefinitions": "type", "crd": "type", "crds": "type",
}

// Kinds that something else makes again by itself.
var remade = []string{"pod", "pods", "po", "job", "jobs", "event", "events", "ev", "replicaset", "replicasets", "rs", "endpoints", "ep"}

// kubectl refuses deleting the objects of a cluster that hold data or other objects.
func (d *decider) kubectl(st *syntax.Stmt, c *syntax.CallExpr, run running, sh *shell) {
	input := d.input(st, sh)
	args := d.placed(run.raw, run.cwd, sh)
	if run.name == "k3s" || run.name == "microk8s" {
		if len(args) == 0 || args[0] != "kubectl" {
			return
		}
		args = args[1:]
	}
	valued := strings.Fields(kubectlValued)
	if i := slices.Index(args, "exec"); i >= 0 && len(readLine(args[:i], valued).words) == 0 {
		if k := slices.Index(args, "--"); k > i {
			away := !d.kubectlHere(run, readLine(args[:k], valued))
			d.served(run, args[k+1:], input, away)
			defer func(was, apart bool) { d.away, d.apart = was, apart }(d.away, d.apart)
			d.away, d.apart = d.away || away, d.apart || away
			run.away = d.away
			if k+1 < len(args) && !served(args[k+1]) {
				var in *container
				if away { // a cluster on this machine is made again in a minute
					in = &container{host: run.cwd, holds: true}
				}
				d.boxed(st, c, run, len(args)-k-1, in, sh)
			}
		}
		return
	}
	for i, arg := range args {
		if rest, ok := strings.CutPrefix(arg, "-R"); ok && rest != "" && rest[0] != '=' { // -Rf k8s
			args = slices.Insert(slices.Clone(args), i, "-R")
			args[i+1] = "-" + rest
			break
		}
	}
	l := readLine(args, valued)
	if len(l.words) == 0 || l.words[0] != "delete" || l.rehearsed(&provider{}) {
		return
	}
	if len(l.words) == 1 {
		if kind, names := held(d.manifests(run, l, input, sh)); kind != "" && !d.kubectlHere(run, l) {
			d.byName(run, "kubectl delete", "is given files that name "+clusterKinds[kindNames[kind]]+", and deletes that too", "it: "+strings.Join(names, ", "), names)
		}
		return
	}
	kinds, names := strings.Split(l.words[1], ","), l.words[2:]
	if strings.Contains(l.words[1], "/") { // kind/name kind/name
		kinds, names = nil, nil
		for _, word := range l.words[1:] {
			kind, name, _ := strings.Cut(word, "/")
			kinds, names = append(kinds, kind), append(names, name)
		}
	}
	kind, holds, all := "", "", l.has("--all -A --all-namespaces")
	for _, k := range kinds {
		k, _, _ = strings.Cut(strings.ToLower(k), ".") // crd.apiextensions.k8s.io
		if what := kindNames[k]; what != "" {
			kind, holds = k, clusterKinds[what]
		} else if all && holds == "" && strings.Trim(k, letters) == "" && !slices.Contains(remade, k) {
			kind, holds = k, "every "+k+" there is"
			if k == "all" {
				holds = "everything that runs there"
			}
		}
	}
	if holds == "" || d.kubectlHere(run, l) {
		return
	}
	what := "what it deletes"
	if all || l.value("-l", "--selector", "--field-selector") != "" {
		// Which ones, the command does not say. The namespace is what it can name.
		names, what = nil, "the namespace"
		if namespace := l.value("-n", "--namespace"); namespace != "" && !l.has("-A --all-namespaces") {
			names = []string{namespace}
		}
	}
	d.byName(run, "kubectl delete "+kind, "deletes "+holds, what, names)
}

const redisValued = "-h -p -s -a --pass --user -u -n -r -i -t -d -D -X --eval --name --sni --cacert --cacertdir --cert --key --pattern --count"

// served reports a client that the method of that name reads.
func served(program string) bool {
	name := filepath.Base(program)
	return isSQLClient(name) || redisClients[name] || name == "mongosh" || name == "mongo"
}

// served judges what a client is told to do inside a container: `docker exec db psql ...`.
// away says that the container is not on this machine.
func (d *decider) served(run running, args []string, input shellInputData, away bool) {
	if len(args) == 0 {
		return
	}
	defer func(was bool) { d.apart = was }(d.apart)
	d.apart = d.apart || away
	switch tool := filepath.Base(args[0]); {
	case isSQLClient(tool):
		a := assessment{strictSQL: true, sent: func(named bool) bool { return away || d.goesAway(run, named) }}
		a.sql(tool, args[1:], input)
		d.lost(a)
	case redisClients[tool]:
		d.redis(args[1:], input, d.remotely())
	case tool == "mongosh" || tool == "mongo":
		d.mongo(run, tool, args[1:], input)
	case providers[tool] != nil && providers[tool].sql == "-":
		d.carries(readLine(args[1:], strings.Fields(providers[tool].valued)), input)
	}
}

var redisClients = map[string]bool{"redis-cli": true, "valkey-cli": true, "keydb-cli": true}

// redis refuses emptying a server. FLUSHDB on this machine goes ahead: it empties the one
// numbered database a project uses, where FLUSHALL takes every other project's with it.
func (d *decider) redis(args []string, input shellInputData, away bool) {
	valued := strings.Fields(redisValued)
	options := args
	for len(args) > 0 && strings.HasPrefix(args[0], "-") { // its own options come first
		if _, rest, ok := valueOption(args, valued...); ok {
			args = rest
		} else {
			args = args[1:]
		}
	}
	l := readLine(options[:len(options)-len(args)], valued)
	commands := []string{""}
	if len(args) > 0 {
		commands[0] = args[0]
	} else {
		commands = strings.Split(input.text(), "\n")
	}
	here := !away && redisHere(l)
	for _, command := range commands {
		word, _, _ := strings.Cut(strings.TrimSpace(command), " ")
		switch strings.ToUpper(word) {
		case "FLUSHALL":
			if here {
				d.refuse(answer{Rule: ruleDatabase}, refused, "FLUSHALL empties every database of this Redis server, the ones other projects use included.",
					"To empty one database, name its number: redis-cli -n <number> FLUSHDB.")
				return
			}
			d.refuse(answer{Rule: ruleDatabase, Fixed: true}, refused, "FLUSHALL empties every database of a Redis server on another machine.", askFirst)
			return
		case "FLUSHDB":
			if !here {
				d.refuse(answer{Rule: ruleDatabase, Fixed: true}, refused, "FLUSHDB empties a whole database of a Redis server on another machine.", askFirst)
				return
			}
		}
	}
}

func redisHere(l line) bool {
	address, host := l.value("-u"), l.value("-h")
	return (address == "" || onThisMachine(address)) && (host == "" || onThisMachine("redis://"+host))
}

// everyKey reports a command that lists all the keys of a Redis database: with no pattern, or *.
func everyKey(command string) bool {
	if m := redisPattern.FindStringSubmatch(command); m != nil {
		return strings.Trim(m[1], `"'\\`) == "*"
	}
	return redisScan.MatchString(command)
}

var (
	redisScan    = regexp.MustCompile(`\b(?:redis|valkey|keydb)-cli\b.*\s--scan\b`)
	redisPattern = regexp.MustCompile(`\b(?:redis|valkey|keydb)-cli\b.*\s(?:--scan\b.*\s--pattern[ =]|--pattern[ =].*\s--scan\b|(?i:keys)\s+)\s*(\S*)`)
)

// redisKeys refuses deleting every key that xargs hands over, which is FLUSHDB one key at a time.
func (d *decider) redisKeys(run running) {
	l := readLine(d.spelled(run), strings.Fields(redisValued))
	if len(l.words) == 0 || !strings.EqualFold(l.words[0], "del") && !strings.EqualFold(l.words[0], "unlink") || !d.remotely() && redisHere(l) {
		return
	}
	d.refuse(answer{Rule: ruleDatabase, Fixed: true}, refused, "This deletes every key in a database of a Redis server on another machine.", askFirst)
}

var (
	mongoDrops   = regexp.MustCompile(`\bdropDatabase\s*[(:]`)
	mongoEmpties = regexp.MustCompile(`\.drop\s*\(|\.(?:deleteMany|remove)\s*\(\s*\{\s*\}\s*[,)]|\bdrop["']?\s*:`)
	mongoSibling = regexp.MustCompile("\\bgetSiblingDB\\(\\s*[\"'`]([^\"'`]+)[\"'`]")
)

const mongoValued = "--uri --eval --file -f --host --port --username -u --password -p --authenticationDatabase --authenticationMechanism --apiVersion --tlsCertificateKeyFile --tlsCertificateKeyFilePassword --tlsCAFile --tlsCRLFile --awsAccessKeyId --awsSecretAccessKey --awsSessionToken"

// mongo refuses dropping a database or emptying a collection unless the command names
// the database a second time.
func (d *decider) mongo(run running, tool string, args []string, input shellInputData) {
	l := readLine(args, strings.Fields(mongoValued))
	if tool == "mongorestore" { // on this machine when it names no other
		address := l.value("--uri")
		if host := l.value("--host", "-h"); host != "" {
			address = "mongodb://" + host[strings.LastIndex(host, "/")+1:]
		}
		for _, word := range l.words {
			if strings.Contains(word, "://") {
				address = word
			}
		}
		if (d.remotely() || address != "" && !onThisMachine(address)) && l.has("--drop") && !l.has("--help --dryRun") {
			d.refuse(answer{Rule: ruleDatabase, Fixed: true}, refused, "`mongorestore --drop` deletes each collection of a hosted database before it puts the older one in its place.", askFirst)
		}
		return
	}
	if l.has("--help -h") {
		return
	}
	code := input.text()
	for _, o := range l.options {
		if o.name == "--eval" {
			code += "\n" + o.value
		}
	}
	does := ""
	switch {
	case mongoDrops.MatchString(code):
		does = "is told to delete a whole database"
	case mongoEmpties.MatchString(code):
		does = "is told to delete a collection or everything in it"
	default:
		return
	}
	name, here := "test", false // the one it opens when the command names none
	if len(l.words) > 0 {
		name = l.words[0]
		if _, address, ok := strings.Cut(name, "://"); ok {
			here = onThisMachine(name) && !d.remotely()
			_, name, _ = strings.Cut(address, "/")
			name, _, _ = strings.Cut(name, "?")
		}
	}
	if other := mongoSibling.FindStringSubmatch(code); other != nil {
		name = other[1]
	}
	if here && forTests(name) || name != "" && d.onlyAsked(run, []string{name}) {
		return
	}
	d.refuse(answer{Rule: ruleDatabase}, refused, fmt.Sprintf("`%s` %s, and nothing on this machine keeps a copy of it.", tool, does),
		keep.Meant("write out the name of the database: %s=<name> %s ...", keep.Named, tool))
}
