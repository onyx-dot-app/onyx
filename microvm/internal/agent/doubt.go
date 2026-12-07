package agent

import (
	"context"
	"errors"

	"github.com/onyx-dot-app/onyx/microvm/internal/apierr"
	pb "github.com/onyx-dot-app/onyx/microvm/proto/hostagent/v1"
)

type doubt struct {
	reason string
	uids   []uint32
}

func (m *Manager) checkDoubt(ctx context.Context, id string, create bool) error {
	m.mu.Lock()
	need := m.doubt[id] != nil || (create && m.needScan)
	m.mu.Unlock()
	if !need {
		return nil
	}
	if err := m.rescan(ctx); err != nil {
		m.log.Error("process scan failed", "sandbox_id", id, "err", err)
		m.mu.Lock()
		inDoubt := m.doubt[id] != nil
		m.mu.Unlock()
		if inDoubt {
			return m.doubtError(id)
		}
		return apierr.New(pb.ErrorReason_CAPACITY_VM_SLOTS,
			"the agent cannot scan its Firecracker processes (%v), so it starts no VM", err)
	}
	m.mu.Lock()
	inDoubt := m.doubt[id] != nil
	m.mu.Unlock()
	if inDoubt {
		return m.doubtError(id)
	}
	return nil
}

func (m *Manager) doubtError(id string) error {
	m.mu.Lock()
	reason := "unknown"
	if d := m.doubt[id]; d != nil {
		reason = d.reason
	}
	m.mu.Unlock()
	path := "the journal record"
	if m.journal != nil {
		path = m.journal.Path(id)
	}
	return apierr.New(pb.ErrorReason_SANDBOX_IN_DOUBT,
		"sandbox %s has a Firecracker process that the agent keeps but could not verify (%s). "+
			"This clears when that process exits. Or fix or remove %s and restart the agent", id, reason, path)
}

func (m *Manager) rescan(ctx context.Context) error {
	if m.adopter == nil {
		return errors.New("no process scanner")
	}
	m.scanMu.Lock()
	defer m.scanMu.Unlock()
	cands, err := m.adopter.Scan()
	if err != nil {
		return err
	}
	live := map[string]bool{}
	m.mu.Lock()
	for _, c := range cands {
		d := m.doubt[c.ID]
		_, building := m.building[c.ID]
		if c.PID == 0 || (d == nil && (m.vms[c.ID] != nil || building)) {
			continue
		}
		live[c.ID] = true
		if d == nil {
			d = &doubt{reason: "a Firecracker process with no verified record"}
			m.doubt[c.ID] = d
			m.log.Error("untracked Firecracker; the sandbox is in doubt", "sandbox_id", c.ID, "pid", c.PID)
		}
		m.reserveLocked(d, c.UID)
	}
	m.needScan = false
	var gone []string
	for id := range m.doubt {
		if !live[id] {
			gone = append(gone, id)
		}
	}
	m.mu.Unlock()

	for _, id := range gone {
		// No process: remove the files it left. Create cannot run for id
		// while the doubt is set.
		if err := m.adopter.Remove(ctx, Candidate{ID: id}); err != nil {
			m.log.Error("remove files of a cleared doubt", "sandbox_id", id, "err", err)
			continue
		}
		m.mu.Lock()
		if d := m.doubt[id]; d != nil {
			for _, uid := range d.uids {
				m.uids.Put(uid)
			}
			delete(m.doubt, id)
		}
		m.mu.Unlock()
		m.log.Info("doubt cleared: the process is gone", "sandbox_id", id)
	}
	return nil
}

func (m *Manager) reserveLocked(d *doubt, uid uint32) {
	for _, u := range d.uids {
		if u == uid {
			return
		}
	}
	if m.uids.Reserve(uid) {
		d.uids = append(d.uids, uid)
	}
}
