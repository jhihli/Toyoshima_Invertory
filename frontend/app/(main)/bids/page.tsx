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
