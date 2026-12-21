// RC90 fix-03c — the photo button of a report. A photo does not wait in the offline queue (there
// is no File Registry to accept it later), so without a connection the screen says it is NOT kept.
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { MediaUploader } from "@/components/media";
import { uploadFile } from "@/components/media/mediaApi";
import { isConnectivityError } from "@/lib/offline";
import { Notice } from "./ui";

export default function ReportPhoto({ onUploaded, testId, ...props }) {
  const { t } = useTranslation();
  const [lost, setLost] = useState(false);
  const upload = async (file, context) => {
    try {
      const r = await uploadFile(file, context);
      setLost(false);
      return r;
    } catch (err) {
      if (isConnectivityError(err)) setLost(true);
      throw err;
    }
  };
  return (
    <>
      <MediaUploader {...props} category="during" multiple label={t("wp02.photo")} upload={upload} onUploaded={onUploaded} testId={testId} />
      {lost && <div className="mt-2"><Notice tone="error" testId={`${testId}-lost`}>{t("wp03.offline.photoLost")}</Notice></div>}
    </>
  );
}
