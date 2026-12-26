package devstack

import (
	"context"
	"errors"
	"strconv"
	"strings"
	"time"

	"github.com/onyx-dot-app/onyx/tools/ods/internal/docker"
)

// ServersProject is the Compose project of the servers that own-data stacks
// share: one Postgres, Redis, OpenSearch and object store on the machine.
// Each stack keeps its data under its own names on these servers.
const ServersProject = "ods-servers"

const (
	// ServersRedisDatabases is the number of databases the shared Redis
	// has. The Redis default of 16 serves only a few stacks.
	ServersRedisDatabases = 256
	// redisFirstDB keeps the Onyx default databases (0, 14 and 15) free, so
	// a client that misses the stack's settings reaches no stack's data.
	redisFirstDB = 16
	// Each stack uses three Redis databases: the application, the Celery
	// result backend and the Celery broker.
	redisDBsPerStack = 3
)

// ownDataKeys are the settings that select the data of an own-data stack.
var ownDataKeys = []string{
	"POSTGRES_DB",
	"OPENSEARCH_INDEX_PREFIX",
	"S3_FILE_STORE_BUCKET_NAME",
	"REDIS_DB_NUMBER",
	"REDIS_DB_NUMBER_CELERY_RESULT_BACKEND",
	"REDIS_DB_NUMBER_CELERY",
}

// The database name survives stack down, unlike the Redis allocation.
func ownDataDatabase(project string) string {
	return strings.ReplaceAll(project, "-", "_")
}

// ownDataEnv names the data of the own-data stack project on the shared
// servers. Open accepts only a project that is valid in each of these names.
func ownDataEnv(project string, redisDB int) map[string]string {
	return map[string]string{
		"POSTGRES_DB":                           ownDataDatabase(project),
		"OPENSEARCH_INDEX_PREFIX":               project + "-",
		"S3_FILE_STORE_BUCKET_NAME":             project,
		"REDIS_DB_NUMBER":                       strconv.Itoa(redisDB),
		"REDIS_DB_NUMBER_CELERY_RESULT_BACKEND": strconv.Itoa(redisDB + 1),
		"REDIS_DB_NUMBER_CELERY":                strconv.Itoa(redisDB + 2),
	}
}

func usesServers(st *State) (bool, error) {
	return st.Servers == ServersProject, nil
}

// SharedDatabasePort returns the published Postgres port, falling back to
// the shared project's lease when Docker cannot report the binding.
func (r *Registry) SharedDatabasePort() (int, error) {
	if actual, err := docker.GetHostPort(docker.ContainerName(ServersProject, "relational_db"), 5432); err == nil {
		return actual, nil
	}
	leases, err := r.Leases()
	if err != nil {
		return 0, err
	}
	dir := sharedProjectDir(r, ServersProject)
	for _, lease := range leases {
		if lease.Root == dir && lease.Name == "POSTGRES_HOST_PORT" {
			return lease.Port, nil
		}
	}
	return 0, nil
}

// LockServers serializes database use with startup and last-user shutdown.
// Acquire it after the checkout and project locks.
func (r *Registry) LockServers(ctx context.Context, wait time.Duration) (func(), error) {
	return (&Stack{StateDir: sharedProjectDir(r, ServersProject)}).Lock(ctx, "shared project lifecycle", wait)
}

// useServers starts the shared servers when they do not run, and gives the
// stack its data on them: its database, and Redis databases that no other
// stack uses. Redis databases that the stack takes again are emptied first,
// so tasks and locks of an earlier user do not reach the stack.
func (s *Stack) useServers(ctx context.Context, p Provider, st *State, opts Options) error {
	dir := sharedProjectDir(s.Registry, ServersProject)
	release, err := s.Registry.LockServers(ctx, opts.LockWait)
	if err != nil {
		return err
	}
	defer release()
	// A record that cannot be read can hold Redis databases, so the
	// allocation stops instead of skipping it.
	users, err := stackUsers(s.Registry, s.StateDir, usesServers, true)
	if err != nil {
		return err
	}
	taken := map[int]bool{}
	for _, user := range users {
		taken[user.RedisDB] = true
	}
	redisDB := st.RedisDB
	fresh := st.Servers != ServersProject || redisDB < redisFirstDB || taken[redisDB]
	if fresh {
		redisDB = 0
		for db := redisFirstDB; db+redisDBsPerStack <= ServersRedisDatabases && redisDB == 0; db += redisDBsPerStack {
			if !taken[db] {
				redisDB = db
			}
		}
		if redisDB == 0 {
			return errors.New("the shared servers have no free Redis databases; run 'ods stack ls' and run 'ods --own-data stack down' for own-data stacks that you do not use")
		}
		// The stack counts as a user before the servers start, so no prune
		// stops them in between. Its Redis databases count only after they
		// are emptied, so a failed start empties them again.
		st.Servers, st.RedisDB = ServersProject, 0
		if err := s.WriteState(st); err != nil {
			return err
		}
	}
	reqs, err := p.InfraPorts(ServersProject)
	if err != nil {
		return err
	}
	ports, err := s.Registry.leaseShared(dir, reqs, len(users) > 0)
	if err != nil {
		return err
	}
	if err := p.ServersUp(ctx, ServersProject, ports); err != nil {
		return err
	}
	if err := p.PrepareData(ctx, ServersProject, ownDataEnv(s.Project, redisDB), fresh); err != nil {
		return err
	}
	st.RedisDB = redisDB
	for name, port := range ports {
		st.Ports[name] = port
	}
	return s.WriteState(st)
}

// leaveServers stops the shared servers when no other own-data stack uses
// them, and then removes the stack's record. The data stays on the servers'
// volumes, so the next `up` finds it.
func (s *Stack) leaveServers(ctx context.Context, st *State, down ComposeDownFunc, wait time.Duration) error {
	if st.Servers == "" {
		return nil
	}
	return s.leaveShared(ctx, st.Servers, usesServers, down, wait, func() error {
		st.Servers, st.RedisDB = "", 0
		// The application must not start against the servers' ports with
		// default data names.
		for name := range st.Ports {
			if isInfraLease(name) {
				delete(st.Ports, name)
			}
		}
		return s.WriteState(st)
	})
}
