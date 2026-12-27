import { ProtectedRoute } from "@/components/auth/protected-route";
import { ShipmentDetailView } from "@/components/operations/shipment-detail";

export default async function ShipmentDetailPage({
  params,
}: {
  params: Promise<{ awb: string }>;
}) {
  const { awb } = await params;
  return (
    <ProtectedRoute requiredPermission="view_shipments">
      <ShipmentDetailView awb={decodeURIComponent(awb)} />
    </ProtectedRoute>
  );
}
