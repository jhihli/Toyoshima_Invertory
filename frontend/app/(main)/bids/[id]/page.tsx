'use client';
import React from 'react';
import { useParams } from 'next/navigation';
import BidDetail from '@/app/ui/bids/BidDetail';

export default function BidDetailPage() {
  const { id } = useParams<{ id: string }>();
  return <BidDetail id={Number(id)} />;
}
