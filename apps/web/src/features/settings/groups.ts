import { useQuery } from "@tanstack/react-query";
import { api, data } from "../../api/client";

export function useGroups() {
  return useQuery({ queryKey: ["groups"], queryFn: () => data(api.GET("/api/groups")) });
}
