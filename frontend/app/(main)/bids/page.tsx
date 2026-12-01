'use client';
import React, { Suspense } from 'react';
import { useRouter, useSearchParams } from 'next/navigation';
import { Tabs } from '@/app/ui/components';
import BidsTab from '@/app/ui/bids/BidsTab';
import InventoryTab from '@/app/ui/bids/InventoryTab';

function BidsPageInner() {
  const router = useRouter();
  const params = useSearchParams();
  const tab = params.get('tab') === 'inventory' ? 'inventory' : 'bids';
  return (
    <div className="fade-in page-pad">
      <div style={{ margin: '0 0 14px' }}>
        <h1 style={{ margin: 0, fontSize: 22, fontWeight: 400, letterSpacing: '-0.015em' }}>Bids / 库存</h1>
        <div style={{ fontSize: 12, color: 'var(--ink-3)', marginTop: 4 }}>
          Chips sold in a buyer bid are taken out of stock as soon as the bid is confirmed.
        </div>
      </div>
      <Tabs value={tab} onChange={v => router.replace(v === 'inventory' ? '/bids?tab=inventory' : '/bids')} tabs={[
        { value: 'bids', label: 'Bids' },
        { value: 'inventory', label: '库存 Inventory' },
      ]} />
      <div style={{ marginTop: 16 }}>
        {tab === 'bids' ? <BidsTab /> : <InventoryTab />}
      </div>
    </div>
  );
}

export default function BidsPage() {
  return <Suspense fallback={null}><BidsPageInner /></Suspense>;
}
