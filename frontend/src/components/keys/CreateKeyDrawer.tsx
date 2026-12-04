import React, { useState } from 'react';
import { SlideDrawer, Button } from '@/components/ui';
import { VirtualAPIKey } from '@/types';
import { api } from '@/api/client';
import { useToast } from '@/context/ToastContext';

interface CreateKeyDrawerProps {
  isOpen: boolean;
  onClose: () => void;
  onKeyCreated?: (newKey: VirtualAPIKey) => void;
}

export const CreateKeyDrawer: React.FC<CreateKeyDrawerProps> = ({
  isOpen,
  onClose,
  onKeyCreated,
}) => {
  const { showToast } = useToast();

  const [name, setName] = useState('');
  const [freeOnly, setFreeOnly] = useState(false);
  const [isCreating, setIsCreating] = useState(false);

  // One-time key reveal state
  const [revealedKey, setRevealedKey] = useState<string | null>(null);

  const handleReset = () => {
    setName('');
    setFreeOnly(false);
    setRevealedKey(null);
    setIsCreating(false);
  };

  const handleClose = () => {
    handleReset();
    onClose();
  };

  const handleCreate = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!name.trim()) return;

    setIsCreating(true);

    try {
      // Call backend API
      const res = await api.keys.create({
        name: name.trim(),
      });

      if (!res?.id || !res?.key) throw new Error('Invalid key creation response');
      if (freeOnly) {
        try {
          await api.keys.updateRouting(res.id, { maximum_cost_per_request: 0 });
        } catch (err) {
          // Never leave an unrestricted key behind if applying the free-only policy fails.
          await api.keys.revoke(res.id).catch(() => {});
          throw err;
        }
      }
      const fullKey = res.key;
      setRevealedKey(fullKey);

      const newKeyObj: VirtualAPIKey = {
        id: res.id,
        name: name.trim(),
        keyPrefix: `${fullKey.slice(0, 15)}…${fullKey.slice(-4)}`,
        strategy: 'Balanced',
        modelAccess: 'All models',
        dailyLimit: 0,
        dailyUsagePercent: 0,
        expiresAt: 'Never',
        weights: { q: 0.5, s: 0.5, a: 0.5 },
        isActive: true,
      };

      onKeyCreated?.(newKeyObj);
      showToast('Key created');
    } catch {
      showToast('Could not create key. Please try again.');
    } finally {
      setIsCreating(false);
    }
  };

  const handleCopyKey = () => {
    if (revealedKey && navigator.clipboard) {
      navigator.clipboard.writeText(revealedKey);
      showToast('Key copied');
    }
  };

  return (
    <SlideDrawer
      isOpen={isOpen}
      onClose={handleClose}
      title={revealedKey ? 'Your API key' : 'Create API key'}
      subtitle={
        revealedKey
          ? 'Save this key now. You will not be able to view it again.'
          : 'Create a virtual key. Configure its routing after creation.'
      }
    >
      {!revealedKey ? (
        <form onSubmit={handleCreate} className="space-y-4 mt-2">
          <div>
            <label className="block text-[13px] text-mute mb-[6px]">Name</label>
            <input
              type="text"
              placeholder="e.g. support-bot"
              value={name}
              onChange={(e) => setName(e.target.value)}
              required
              className="w-full px-[14px] py-[11px] rounded-input border border-line bg-white text-ink text-sm focus:border-violet focus:outline-none transition-colors"
            />
          </div>

          <label className="flex items-start gap-2.5 p-3 rounded-[12px] border border-line bg-white/70 cursor-pointer">
            <input
              type="checkbox"
              checked={freeOnly}
              onChange={(e) => setFreeOnly(e.target.checked)}
              className="mt-0.5 h-4 w-4 accent-violet rounded border-line"
            />
            <span className="text-[13px] text-ink leading-snug">
              <span className="font-medium block">Free models only</span>
              <span className="text-mute text-[12px]">
                Restrict this key to zero-cost models (sets max cost per request to $0).
              </span>
            </span>
          </label>

          <div className="pt-3">
            <Button
              type="submit"
              variant="dark"
              disabled={isCreating || !name.trim()}
              className="w-full"
            >
              {isCreating ? 'Creating key…' : 'Create key'}
            </Button>
          </div>
        </form>
      ) : (
        /* One-time key reveal dialog */
        <div className="space-y-4 mt-3 animate-in">
          <div className="p-[14px] px-4 rounded-[14px] bg-[rgba(91,61,255,0.08)] text-[13.5px] text-ink leading-relaxed">
            <b>Copy your key now.</b> Relay stores only a cryptographic hash, so it can’t be shown again.
          </div>

          <div className="font-mono text-[13px] break-all p-[14px] rounded-[12px] bg-ink text-[#E8E4FF] select-all shadow-inner border border-ink/40">
            {revealedKey}
          </div>

          <div className="pt-2 flex flex-col gap-2">
            <Button variant="dark" onClick={handleCopyKey} className="w-full">
              Copy key
            </Button>
            <Button variant="line" onClick={handleClose} className="w-full">
              Done
            </Button>
          </div>
        </div>
      )}
    </SlideDrawer>
  );
};
