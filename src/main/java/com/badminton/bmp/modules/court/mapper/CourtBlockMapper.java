package com.badminton.bmp.modules.court.mapper;

import com.badminton.bmp.modules.court.entity.CourtBlock;
import org.apache.ibatis.annotations.Delete;
import org.apache.ibatis.annotations.Insert;
import org.apache.ibatis.annotations.Mapper;
import org.apache.ibatis.annotations.Options;
import org.apache.ibatis.annotations.Param;
import org.apache.ibatis.annotations.Select;

import java.time.LocalDate;
import java.time.LocalTime;
import java.util.List;

@Mapper
public interface CourtBlockMapper {

    @Select("SELECT * FROM sys_court_block WHERE id = #{id}")
    CourtBlock findById(@Param("id") Long id);

    @Select("SELECT * FROM sys_court_block WHERE court_id = #{courtId} " +
            "AND block_date >= #{fromDate} AND block_date <= #{toDate} " +
            "ORDER BY block_date, start_time")
    List<CourtBlock> findByCourtAndRange(@Param("courtId") Long courtId,
                                         @Param("fromDate") LocalDate fromDate,
                                         @Param("toDate") LocalDate toDate);

    @Select("SELECT COUNT(*) FROM sys_court_block WHERE court_id = #{courtId} " +
            "AND block_date = #{blockDate} AND start_time < #{endTime} AND end_time > #{startTime}")
    int countOverlap(@Param("courtId") Long courtId,
                     @Param("blockDate") LocalDate blockDate,
                     @Param("startTime") LocalTime startTime,
                     @Param("endTime") LocalTime endTime);

    @Insert("INSERT INTO sys_court_block (court_id, block_date, start_time, end_time, reason, operator_id, operator_name, create_time) " +
            "VALUES (#{courtId}, #{blockDate}, #{startTime}, #{endTime}, #{reason}, #{operatorId}, #{operatorName}, #{createTime})")
    @Options(useGeneratedKeys = true, keyProperty = "id")
    int insert(CourtBlock block);

    @Delete("DELETE FROM sys_court_block WHERE id = #{id}")
    int deleteById(@Param("id") Long id);
}
