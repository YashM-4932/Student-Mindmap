import { createContext, useCallback, useContext, useEffect, useState } from "react";
import { api } from "../services/api.js";

const KEY = "sm_student";
const StudentContext = createContext(null);

function readStored() {
  try {
    return localStorage.getItem(KEY) || "";
  } catch {
    return "";
  }
}

export function StudentProvider({ children }) {
  const [students, setStudents] = useState([]);
  const [current, setCurrent] = useState(readStored);
  const [error, setError] = useState(null);

  const select = useCallback((id) => {
    setCurrent(id);
    try {
      localStorage.setItem(KEY, id);
    } catch {
      /* remembered for this visit only */
    }
  }, []);

  const refresh = useCallback(async () => {
    try {
      const list = await api.students();
      setStudents(list);
      setError(null);
      setCurrent((cur) => {
        if (cur && list.some((s) => s.student_id === cur)) return cur;
        return list.length ? list[0].student_id : "";
      });
      return list;
    } catch (e) {
      setError(e);
      return [];
    }
  }, []);

  useEffect(() => {
    refresh();
  }, [refresh]);

  return (
    <StudentContext.Provider value={{ students, current, select, refresh, error }}>{children}</StudentContext.Provider>
  );
}

export const useStudent = () => useContext(StudentContext);
