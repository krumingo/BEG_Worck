// RC90 WP-08 — what the receipt form chooses from. A list the role may not read stays empty;
// only the projects are needed, so only their failure is shown.
import { useEffect, useState } from "react";
import { companyAccounts, listPeople, listProjects, listVehicles, myAccountable, myRequests } from "./receiptsApi";
import { isOffice } from "./formState";

const none = () => [];

export default function useReceiptLists(user) {
  const [lists, setLists] = useState(null);
  const id = user?.id;
  const role = user?.role;
  useEffect(() => {
    let live = true;
    Promise.all([
      listProjects().then((rows) => ({ rows })).catch(() => ({ rows: [], failed: true })),
      role === "Worker" ? [] : listVehicles(id).catch(none),       // Р193: the car is not for the worker
      myRequests().catch(none),
      myAccountable().then((d) => d?.report?.balance || 0).catch(() => 0),
      isOffice(role) ? companyAccounts().catch(none) : [],
      isOffice(role) ? listPeople().catch(none) : [],
    ]).then(([projects, vehicles, requests, balance, accounts, people]) => {
      if (live) setLists({ projects: projects.rows, projectsFailed: !!projects.failed, vehicles, requests, balance, accounts, people });
    });
    return () => { live = false; };
  }, [id, role]);
  return lists;
}
